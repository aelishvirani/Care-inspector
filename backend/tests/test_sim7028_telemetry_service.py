import unittest
from unittest.mock import patch, MagicMock, AsyncMock

from collector.pi_telemetry_service import run_service


class SIM7028TelemetryServiceTests(
    unittest.IsolatedAsyncioTestCase
):

    @patch("collector.pi_telemetry_service.send_from_pi")
    @patch("collector.pi_telemetry_service.cloud_transaction")
    async def test_sim7028_telemetry_integration(
        self, transaction, send
    ):
        transport = MagicMock()
        transaction.return_value.__enter__.return_value = transport

        send.return_value = {
            "status": "stored",
            "device_id": "test-printer",
        }

        reading = {"device_id": "test-printer"}
        target = MagicMock()

        async def monitor(url, target, printer_id, **kwargs):
            result = kwargs["send"](url, reading)
            self.assertEqual(result["status"], "stored")

        await run_service(
            {
                "CARE_INSPECTOR_BACKEND_URL":
                    "https://care.example.org",
                "CARE_INSPECTOR_TRANSPORT": "sim7028",
            },
            get_target=lambda url, env: target,
            identify=lambda target: "test-printer",
            monitor=monitor,
        )

        send.assert_called_once_with(
            "https://care.example.org",
            reading,
            post=transport,
        )

        transaction.return_value.__enter__.assert_called_once()
        transaction.return_value.__exit__.assert_called_once()

    async def test_sim7028_rejects_http(self):
        with self.assertRaises(ValueError):
            await run_service({
                "CARE_INSPECTOR_BACKEND_URL":
                    "http://127.0.0.1:8000",
                "CARE_INSPECTOR_TRANSPORT": "sim7028",
            })

    async def test_cloud_targets_not_yet_supported(self):
        with self.assertRaises(ValueError):
            await run_service({
                "CARE_INSPECTOR_BACKEND_URL":
                    "https://care.example.org",
                "CARE_INSPECTOR_TRANSPORT": "sim7028",
                "CARE_INSPECTOR_PRINTER_CONFIG_SOURCE":
                    "cloud",
            })

    async def test_invalid_transport(self):
        with self.assertRaises(ValueError):
            await run_service({
                "CARE_INSPECTOR_BACKEND_URL":
                    "https://care.example.org",
                "CARE_INSPECTOR_TRANSPORT": "unknown",
            })


if __name__ == "__main__":
    unittest.main()
