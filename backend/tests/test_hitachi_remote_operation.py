import unittest
from unittest.mock import AsyncMock, Mock

from collector.printers.hitachi_modbus import HitachiModbusPrinter


class HitachiRemoteOperationTests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.driver = HitachiModbusPrinter(
            host="127.0.0.1",
            device_id=1,
        )
        self.driver.client = Mock()

        self.driver._read_input_registers = AsyncMock(
            return_value=[0]
        )

        self.driver._connection_status = Mock(
            return_value="online"
        )

        self.response = Mock()
        self.response.isError.return_value = False

    async def test_modern_interface(self):
        calls = []

        async def write(address, value, *, device_id):
            calls.append((address, value, device_id))
            return self.response

        self.driver.client.write_register = write

        await self.driver.start()
        await self.driver.stop()

        self.assertEqual(calls, [
            (0x2494, 0, 1),
            (0x2494, 1, 1),
        ])

    async def test_legacy_interface(self):
        calls = []

        async def write(address, value, *, slave):
            calls.append((address, value, slave))
            return self.response

        self.driver.client.write_register = write

        await self.driver.start()
        await self.driver.stop()

        self.assertEqual(calls, [
            (0x2494, 0, 1),
            (0x2494, 1, 1),
        ])

    async def test_offline_printer_rejected(self):
        self.driver._connection_status.return_value = "offline"
        self.driver.client.write_register = AsyncMock()

        with self.assertRaises(RuntimeError):
            await self.driver.start()

        self.driver.client.write_register.assert_not_called()

    async def test_write_failure(self):
        self.response.isError.return_value = True

        async def write(address, value, *, device_id):
            return self.response

        self.driver.client.write_register = write

        with self.assertRaises(RuntimeError):
            await self.driver.start()

    async def test_unsupported_interface_rejected(self):
        async def write(address, value):
            self.fail("Unsupported interface must not be called")

        self.driver.client.write_register = write

        with self.assertRaises(RuntimeError):
            await self.driver.start()
