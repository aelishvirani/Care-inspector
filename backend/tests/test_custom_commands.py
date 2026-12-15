"""Custom printer commands: hex Modbus register writes, end to end."""

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from backend.app.command_protocol_validation import (
    parse_modbus_write as server_parse,
)
from backend.app.models import Device
from backend.app.pi_command_queue import PiQueuedCommand
from backend.app.printer_commands import PrinterCommand
from backend.tests.test_pi_link import PiLinkTests
from backend.tests.test_pi_physical_execution import (
    FakeUxModbus,
    PhysicalExecutionTests,
    Response,
    physical_command,
    rejected,
)
from collector.pi_custom_command import (
    parse_modbus_write,
    parse_register_allowlist,
    registers_allowed,
)


class ParserTests(unittest.TestCase):

    def test_write_single_register(self):
        write = parse_modbus_write("06 24 94 00 01")
        self.assertEqual((write.function, write.address, write.values),
                         (0x06, 0x2494, (1,)))

    def test_write_multiple_registers(self):
        write = parse_modbus_write("10 25 00 00 02 04 00 01 00 0A")
        self.assertEqual((write.address, write.values), (0x2500, (1, 10)))
        self.assertEqual(list(write.registers), [0x2500, 0x2501])

    def test_only_register_writes_accepted(self):
        for bad in (
            "03 00 00 00 01",        # read holding registers
            "05 00 01 FF 00",        # write coil
            "08 00 00 00 00",        # diagnostics
            "06 24 94 00",           # too short
            "06 24 94 00 01 02",     # too long
            "10 25 00 00 02 03 00 01 00",  # wrong byte count
            "10 25 00 00 11 22" + "00" * 34,  # 17 registers
            "0G",
            "",
        ):
            with self.subTest(bad):
                with self.assertRaises(ValueError):
                    parse_modbus_write(bad)

    def test_backend_and_pi_parse_identically(self):
        for code in ("06 24 94 00 00", "10 25 00 00 01 02 12 34"):
            self.assertEqual(
                tuple(server_parse(code)), tuple(parse_modbus_write(code))
            )

    def test_allowlist(self):
        allow = parse_register_allowlist("0x2494, 0x2500-0x2501")
        self.assertTrue(registers_allowed(
            parse_modbus_write("06 24 94 00 01"), allow))
        self.assertTrue(registers_allowed(
            parse_modbus_write("10 25 00 00 02 04 00 01 00 02"), allow))
        self.assertFalse(registers_allowed(
            parse_modbus_write("10 25 01 00 02 04 00 01 00 02"), allow))
        self.assertFalse(registers_allowed(
            parse_modbus_write("06 00 01 00 01"), []))


class FakeUxWithRegisters(FakeUxModbus):

    async def write_registers(self, address, values, device_id):
        assert self.connected and device_id == 1
        self.writes.append((address, tuple(values)))
        return Response()


def custom_command(hex_code):
    command = physical_command("physical_custom")
    command["hex_code"] = hex_code
    return command


class CustomExecutionTests(unittest.TestCase):

    harness = PhysicalExecutionTests.harness

    def test_allowed_write_is_sent_once_and_reported_written(self):
        h = self.harness(
            CARE_INSPECTOR_CUSTOM_WRITE_REGISTERS="0x2490-0x24A0",
        )
        outcome = h.run(custom_command("06 24 95 00 01"))
        self.assertEqual(h.printer.writes, [(0x2495, 1)])
        self.assertEqual(
            outcome, ("completed", "physical_written", "written_2495"),
        )
        self.assertFalse(h.printer.connected)

    def test_multiple_register_write(self):
        h = self.harness(
            FakeUxWithRegisters(),
            CARE_INSPECTOR_CUSTOM_WRITE_REGISTERS="0x2500-0x2501",
        )
        outcome = h.run(custom_command("10 25 00 00 02 04 00 01 00 02"))
        self.assertEqual(h.printer.writes, [(0x2500, (1, 2))])
        self.assertEqual(outcome.result, "physical_written")

    def test_register_outside_allowlist_never_written(self):
        h = self.harness(
            CARE_INSPECTOR_CUSTOM_WRITE_REGISTERS="0x2494",
        )
        outcome = h.run(custom_command("06 24 95 00 01"))
        self.assertEqual(h.printer.writes, [])
        self.assertEqual(outcome, rejected("custom_register_not_allowed"))

    def test_no_allowlist_means_no_custom_command(self):
        h = self.harness()
        self.assertEqual(
            h.run(custom_command("06 24 94 00 01")),
            rejected("custom_register_not_allowed"),
        )
        self.assertEqual(h.printer.writes, [])

    def test_non_write_hex_rejected(self):
        h = self.harness(
            CARE_INSPECTOR_CUSTOM_WRITE_REGISTERS="0x0000-0xFFFF",
        )
        self.assertEqual(
            h.run(custom_command("03 00 00 00 01")),
            rejected("invalid_custom_command"),
        )
        self.assertEqual(h.printer.writes, [])

    def test_master_switch_still_applies(self):
        h = self.harness(
            CARE_INSPECTOR_CUSTOM_WRITE_REGISTERS="0x2495",
            CARE_INSPECTOR_ENABLE_PHYSICAL_COMMANDS="0",
        )
        self.assertEqual(
            h.run(custom_command("06 24 95 00 01")),
            rejected("physical_execution_disabled"),
        )
        self.assertEqual(h.printer.writes, [])

    def test_works_while_printer_shows_fault(self):
        h = self.harness(
            FakeUxModbus(operation=0x004B, warning=0x0031),
            CARE_INSPECTOR_CUSTOM_WRITE_REGISTERS="0x2495",
        )
        outcome = h.run(custom_command("06 24 95 00 01"))
        self.assertEqual(outcome.result, "physical_written")

    def test_wrong_printer_never_written(self):
        h = self.harness(
            FakeUxModbus(serial=999),
            CARE_INSPECTOR_CUSTOM_WRITE_REGISTERS="0x2495",
        )
        outcome = h.run(custom_command("06 24 95 00 01"))
        self.assertEqual(outcome.result, "physical_rejected")
        self.assertEqual(h.printer.writes, [])

    def test_refused_write(self):
        h = self.harness(
            FakeUxModbus(refuse=True),
            CARE_INSPECTOR_CUSTOM_WRITE_REGISTERS="0x2495",
        )
        outcome = h.run(custom_command("06 24 95 00 01"))
        self.assertEqual(outcome.result, "physical_refused")


class CustomQueueTests(unittest.TestCase):

    def setUp(self):
        backend = PiLinkTests()
        self.addCleanup(backend.doCleanups)
        backend.setUp()
        self.backend = backend
        PrinterCommand.__table__.create(
            backend.session.kw["bind"], checkfirst=True,
        )
        from backend.app import audit
        p = patch.object(audit, "SessionLocal", backend.session, create=True)
        p.start()
        self.addCleanup(p.stop)

    def add(self, hex_code, name="Clear error"):
        with self.backend.session() as db:
            command = PrinterCommand(
                device_id=self.backend.device_id, name=name,
                hex_code=hex_code,
            )
            db.add(command)
            db.commit()
            return command.id

    def queue(self, printer_command_id):
        with patch("backend.app.audit.log_audit"):
            return self.backend.client.post(
                f"/api/secure/pi-commands/{self.backend.device_id}"
                f"/physical/custom/{printer_command_id}"
            )

    def test_custom_command_reaches_pi_with_its_hex(self):
        response = self.queue(self.add("06249500 01"))
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["command"], "physical_custom")
        self.assertEqual(response.json()["command_name"], "Clear error")

        commands = self.backend.link.exchange(physical=True)["commands"]
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0]["command"], "physical_custom")
        self.assertEqual(commands[0]["hex_code"], "0624950001")

        command_id = commands[0]["command_id"]
        acks = [(command_id, "physical_written", "written_2495")]
        self.backend.link.exchange(acks=acks)

        status = self.backend.client.get(
            f"/api/secure/pi-commands/{self.backend.device_id}"
            f"/status/{command_id}"
        ).json()
        self.assertEqual(status["state"], "completed")
        self.assertEqual(status["result"], "written")
        self.assertTrue(status["accepted"])
        self.assertFalse(status["verified"])
        self.assertFalse(status["physical_execution"])

        with self.backend.session() as db:
            self.assertEqual(
                db.get(Device, self.backend.device_id).status, "stopped",
            )

    def test_non_write_hex_cannot_be_queued(self):
        response = self.queue(self.add("03 00 00 00 01"))
        self.assertEqual(response.status_code, 400)
        with self.backend.session() as db:
            self.assertEqual(db.query(PiQueuedCommand).count(), 0)

    def test_customer_cannot_run_custom_command(self):
        command = self.add("06 24 95 00 01")
        self.backend.user.role = "CUSTOMER"
        self.assertEqual(self.queue(command).status_code, 403)

    def test_command_of_another_printer_refused(self):
        with self.backend.session() as db:
            db.add(Device(
                device_id="other-printer", source="x", online=True,
                status="stopped", temperature_c=0, pressure_mpa=0,
                customer_id=42, last_seen=datetime.now(timezone.utc),
            ))
            db.add(PrinterCommand(
                id=99, device_id="other-printer", name="x",
                hex_code="0624950001",
            ))
            db.commit()
        self.assertEqual(self.queue(99).status_code, 404)

    def test_queue_switch_still_applies(self):
        command = self.add("06 24 95 00 01")
        with patch.dict("os.environ", {
            "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_QUEUE": "0",
        }):
            self.assertEqual(self.queue(command).status_code, 403)


if __name__ == "__main__":
    unittest.main()
