"""Hitachi measurement regression tests without physical hardware."""

import unittest
from unittest.mock import AsyncMock

from collector.printers.hitachi_modbus import HitachiModbusPrinter


class HitachiGroupedReadsTests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.driver = HitachiModbusPrinter(
            host="127.0.0.1",
            device_id=1,
        )

        self.registers = {
            0x0000: 0x0031,
            0x0001: 0x0031,
            0x0002: 0x0031,
            0x0003: 0,
            0x0008: 0x0030,
            0x0020: 0,
            0x0021: 12345,
            0x0050: 100,
            0x0051: 200,
            0x0052: 0,
            0x0053: 12540,
            0x0054: 0,
            0x0055: 500,
            0x0056: 1,
            0x0057: 100,
            0x0058: 250,
            0x0059: 26,
            0x005A: 65,
            0x005B: 120,
            0x005C: 640,
            0x0BEB: 5,
            0x0BEC: 6,
        }

        for offset, char in enumerate("UX2"):
            self.registers[0x0010 + offset] = ord(char)

        for offset, char in enumerate("TEST-INK"):
            self.registers[0x0022 + offset] = ord(char)

        async def read(address, count=1):
            return [
                self.registers.get(address + i, 0)
                for i in range(count)
            ]

        self.driver._read_input_registers = AsyncMock(
            side_effect=read
        )

    async def test_measurement_values_preserved(self):
        result = await self.driver.read_measurement()

        expected = {
            "device_id": "hitachi-ux2-real-001",
            "source": "hitachi_modbus",
            "online": True,
            "status": "ready",
            "model_name": "UX2",
            "serial_number": 12345,
            "serial_number_raw_words": [0, 12345],
            "ink_name": "TEST-INK",
            "print_count": 12540,
            "print_count_raw_words": [0, 12540],
            "temperature_c": 26,
            "pressure_mpa": 0.250,
            "ink_operating_time_hours": 100,
            "cumulative_operation_time_hours": 500,
            "ink_remaining_raw": 5,
            "ink_remaining_label": "level_5",
            "makeup_remaining_raw": 6,
            "makeup_remaining_label": "level_6",
            "warning_status_raw": 0,
            "operation_status_raw": 0x0031,
            "deflection_voltage_kv": 6.5,
            "excitation_frequency_khz": 64.0,
            "ink_level_percent": None,
            "makeup_level_percent": None,
        }

        for key, value in expected.items():
            self.assertEqual(result[key], value, key)

        self.assertIn("timestamp", result)

    async def test_status_follows_operation_register_not_detail(self):
        # UX-D150W: 0x0008 read "starting" while 0x0002 said stopped.
        self.registers[0x0002] = 0x0030
        self.registers[0x0008] = 0x00F0

        result = await self.driver.read_measurement()

        self.assertEqual(result["status"], "stopped")

    async def test_unknown_operation_status_is_not_shown_as_stopped(self):
        # 0x34 was seen with the printer's Online switch off; not decoded.
        self.registers[0x0002] = 0x0034

        result = await self.driver.read_measurement()

        self.assertEqual(result["status"], "unknown_0x0034")

    async def test_fault_code_is_reported_as_fault(self):
        # 0x4B: observed with error 016 on the UX-D150W.
        self.registers[0x0002] = 0x004B

        result = await self.driver.read_measurement()

        self.assertEqual(result["status"], "fault")

    async def test_printer_signals(self):
        self.registers[0x0000] = 0x0031
        self.registers[0x0003] = 0x0030
        result = await self.driver.read_measurement()
        self.assertIs(result["remote_control"], True)
        self.assertIs(result["warning_active"], False)

        self.registers[0x0000] = 0x0030
        self.registers[0x0003] = 0x0041
        result = await self.driver.read_measurement()
        self.assertIs(result["remote_control"], False)
        self.assertIs(result["warning_active"], True)

        self.registers[0x0000] = 0x0099
        result = await self.driver.read_measurement()
        self.assertIsNone(result["remote_control"])

    async def test_current_register_request_count(self):
        await self.driver.read_measurement()

        requests = [
            (call.args[0],
             call.args[1] if len(call.args) > 1 else 1)
            for call in self.driver._read_input_registers.await_args_list
        ]

        self.assertEqual(requests, [
            (0x0000, 4),
            (0x0008, 1),
            (0x0BEB, 2),
            (0x0010, 28),
            (0x0050, 13),
        ])


if __name__ == "__main__":
    unittest.main()
