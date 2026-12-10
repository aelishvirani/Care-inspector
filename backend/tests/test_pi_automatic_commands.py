import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

from collector.pi_telemetry_service import monitor_one_printer


class PiAutomaticCommandTests(unittest.IsolatedAsyncioTestCase):

    async def run_monitor(self, enabled):
        driver = Mock()
        driver.connect = AsyncMock(return_value=True)
        driver.disconnect = AsyncMock()
        driver.read_measurement = AsyncMock(
            return_value={"device_id": "test-printer"}
        )

        send = Mock(return_value={
            "status": "stored",
            "device_id": "test-printer",
        })

        stopped = False

        async def sleep(seconds):
            nonlocal stopped
            stopped = True

        with patch.dict(os.environ, {
            "CARE_INSPECTOR_ENABLE_COMMAND_POLLING": enabled
        }):
            with patch(
                "collector.pi_telemetry_service.fetch_once"
            ) as fetch:
                fetch.return_value = []

                await monitor_one_printer(
                    "https://example.invalid",
                    Mock(),
                    "test-printer",
                    build_driver=Mock(return_value=driver),
                    send=send,
                    should_stop=lambda: stopped,
                    sleep=sleep,
                )

                send.assert_called_once()
                driver.disconnect.assert_awaited_once()
                driver.start.assert_not_called()
                driver.stop.assert_not_called()

                return fetch.call_count

    async def test_polling_enabled(self):
        self.assertEqual(await self.run_monitor("1"), 1)

    async def test_polling_disabled(self):
        self.assertEqual(await self.run_monitor("0"), 0)
