"""Physical Start/Stop execution: complete command lifecycle.

Runs the real HitachiModbusPrinter start()/stop() code against an in-memory
Modbus client that behaves like the UX printer, the real worker, journal,
signed client and backend API. Nothing is transmitted to any hardware.
"""

import asyncio
import tempfile
import threading
import unittest
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from backend.app.models import Device, User
from backend.app.pi_command_queue import PiQueuedCommand
from backend.app.printer_discovery_links import PrinterDiscoveryLink
from backend.app.pi_signed_discovery import collector_id_for_pi
from backend.tests import test_pi_command_api as api_fixture

from collector import pi_physical_service as worker
from collector.pi_command_client import (
    acknowledge_physical_command,
    fetch_physical_commands,
)
from collector.pi_operation_journal import (
    claim_physical_command,
    get_command_state,
    mark_physical_transmission,
    pending_physical_acknowledgements,
)
from collector.printer_access import printer_access
from collector.printer_detection import PrinterTarget, _stable_device_id
from collector.printers.hitachi_modbus import HitachiModbusPrinter


SERIAL = 12345
TARGET = PrinterTarget(
    host="192.168.50.1", port=502, protocol="modbus", manufacturer="Hitachi",
)
DEVICE_ID = _stable_device_id(TARGET, str(SERIAL))
REMOTE = HitachiModbusPrinter.REG_REMOTE_OPERATION


class Response:
    def __init__(self, registers=(), error=False):
        self.registers = list(registers)
        self._error = error

    def isError(self):
        return self._error


class FakeUxModbus:
    """In-memory UX printer: Modbus input registers and remote operation."""

    def __init__(self, *, model="UX-D150W", serial=SERIAL, operation=0x0030,
                 warning=0x0030, connection=0x0031, transition_reads=2,
                 started_code=0x0031, write_error=None, refuse=False,
                 after_write=None):
        self.model = model
        self.serial = serial
        self.operation = operation
        self.warning = warning
        self.connection = connection
        self.transition_reads = transition_reads
        self.started_code = started_code
        self.write_error = write_error
        self.refuse = refuse
        self.after_write = after_write
        self.writes = []
        self.pending = None
        self.connected = False

    async def connect(self):
        self.connected = True
        return True

    def close(self):
        self.connected = False

    async def read_input_registers(self, address, count, device_id):
        assert self.connected and device_id == 1
        if address == 0x0000:
            if self.pending is not None:
                self.remaining -= 1
                if self.remaining <= 0:
                    self.operation, self.pending = self.pending, None
            regs = [self.connection, 0x0031, self.operation, self.warning]
            return Response(regs[:count])
        if address == 0x0010:
            model = [ord(c) for c in self.model][:16]
            model += [0] * (16 - len(model))
            serial = [self.serial >> 16, self.serial & 0xFFFF]
            return Response(model + serial + [0] * 10)
        raise AssertionError(f"Unexpected read at 0x{address:04X}")

    async def write_register(self, address, value, device_id):
        assert self.connected and device_id == 1
        if self.write_error is not None:
            self.writes.append((address, value))
            raise self.write_error
        self.writes.append((address, value))
        if self.refuse:
            return Response(error=True)
        if self.after_write is not None:
            self.pending = self.after_write
        else:
            self.pending = self.started_code if value == 0 else 0x0030
        self.remaining = self.transition_reads
        return Response()


def commissioned_env(**overrides):
    env = {
        "CARE_INSPECTOR_BACKEND_URL": "https://test.invalid",
        "CARE_INSPECTOR_PHYSICAL_DEVICE_ID": DEVICE_ID,
        "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_DELIVERY": "1",
        "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMANDS": "1",
        "CARE_INSPECTOR_PHYSICAL_COMMISSIONED": "1",
        "CARE_INSPECTOR_PHYSICAL_SERIAL": str(SERIAL),
        "CARE_INSPECTOR_UX_READY_STATUS": "0x0031",
        "CARE_INSPECTOR_PHYSICAL_VERIFY_SECONDS": "30",
    }
    env.update(overrides)
    return env


def physical_command(operation="physical_start", *, device_id=DEVICE_ID,
                     expires_in=120):
    return {
        "command_id": str(uuid4()),
        "device_id": device_id,
        "command": operation,
        "mode": "physical",
        "physical_execution": False,
        "expires_at": (
            datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        ).isoformat(),
    }


@asynccontextmanager
async def free_access(environ=None, timeout=0):
    yield


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds


class ExecutionHarness:
    """Builds execute_physical_command with an in-memory printer."""

    def __init__(self, test, printer, env):
        self.printer = printer
        self.env = env
        self.clock = FakeClock()
        self.built = []
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.journal = Path(tmp.name) / "journal.sqlite3"
        env.setdefault("CARE_INSPECTOR_PHYSICAL_JOURNAL", str(self.journal))
        env.setdefault(
            "CARE_INSPECTOR_PRINTER_LOCK", str(Path(tmp.name) / "printer.lock")
        )

    def build_driver(self, target, *, printer_id):
        driver = HitachiModbusPrinter(
            host=target.host, port=target.port, device_id=1,
            printer_id=printer_id,
        )
        driver.client = self.printer
        self.built.append(driver)
        return driver

    def execute(self, command, settings, environ, *, db_path):
        return worker.execute_physical_command(
            command, settings, environ, db_path=db_path,
            get_target=lambda url, env: TARGET,
            build_driver=self.build_driver,
            access=free_access,
            sleep=self.clock.sleep,
            monotonic=self.clock.monotonic,
        )

    def run(self, command):
        settings = worker.load_physical_settings(self.env)
        claim_physical_command(
            settings.journal, command["command_id"], command["command"]
        )
        return asyncio.run(
            self.execute(command, settings, self.env, db_path=settings.journal)
        )


def setUpModule():
    # The driver paces real Modbus requests; not needed in memory.
    global _sleep_patch
    _sleep_patch = patch(
        "collector.printers.hitachi_modbus.asyncio.sleep", new=AsyncMock()
    )
    _sleep_patch.start()


def tearDownModule():
    _sleep_patch.stop()


class PhysicalExecutionTests(unittest.TestCase):

    def harness(self, printer=None, **env):
        return ExecutionHarness(
            self, printer or FakeUxModbus(), commissioned_env(**env)
        )

    def test_start_uses_existing_driver_and_verifies_ready(self):
        h = self.harness()
        outcome = h.run(physical_command("physical_start"))
        self.assertEqual(h.printer.writes, [(REMOTE, 0)])
        self.assertEqual(outcome, ("completed", "physical_verified", "ready_0031"))
        self.assertFalse(h.printer.connected)

    def test_stop_uses_existing_driver_and_verifies_stopped(self):
        h = self.harness(FakeUxModbus(operation=0x0031))
        outcome = h.run(physical_command("physical_stop"))
        self.assertEqual(h.printer.writes, [(REMOTE, 1)])
        self.assertEqual(outcome, ("completed", "physical_verified", "stopped_0030"))

    def test_stop_already_stopped_sends_nothing(self):
        h = self.harness(FakeUxModbus(operation=0x0030, warning=0x0031))
        outcome = h.run(physical_command("physical_stop"))
        self.assertEqual(h.printer.writes, [])
        self.assertEqual(outcome.result, "physical_already_in_state")
        self.assertEqual(outcome.detail, "already_stopped")

    def test_start_already_ready_sends_nothing(self):
        h = self.harness(FakeUxModbus(operation=0x0031))
        outcome = h.run(physical_command("physical_start"))
        self.assertEqual(h.printer.writes, [])
        self.assertEqual(outcome, ("completed", "physical_already_in_state",
                                   "already_ready"))

    def test_unknown_state_never_written(self):
        for operation in ("physical_start", "physical_stop"):
            h = self.harness(FakeUxModbus(operation=0x0055))
            outcome = h.run(physical_command(operation))
            self.assertEqual(h.printer.writes, [])
            self.assertEqual(outcome, rejected("operation_state_unknown"))

    def test_gates_block_before_driver_construction(self):
        cases = {
            "physical_execution_disabled": {
                "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMANDS": "0"},
            "not_commissioned": {"CARE_INSPECTOR_PHYSICAL_COMMISSIONED": "0"},
            "serial_not_commissioned": {"CARE_INSPECTOR_PHYSICAL_SERIAL": ""},
            "ready_status_not_commissioned": {
                "CARE_INSPECTOR_UX_READY_STATUS": ""},
            "invalid_commissioning_values": {
                "CARE_INSPECTOR_UX_READY_STATUS": "0x0030"},
        }
        for detail, env in cases.items():
            with self.subTest(detail):
                h = self.harness(**env)
                outcome = h.run(physical_command("physical_start"))
                self.assertEqual(outcome, rejected(detail))
                self.assertEqual(h.built, [])

    def test_stop_does_not_need_ready_status(self):
        h = self.harness(FakeUxModbus(operation=0x0031),
                         CARE_INSPECTOR_UX_READY_STATUS="")
        outcome = h.run(physical_command("physical_stop"))
        self.assertEqual(outcome.result, "physical_verified")

    def test_wrong_target_and_expired_commands_rejected(self):
        h = self.harness()
        self.assertEqual(
            h.run(physical_command(device_id="printer-other")),
            rejected("printer_identity_mismatch"),
        )
        self.assertEqual(
            h.run(physical_command(expires_in=-1)),
            rejected("expired_before_transmission"),
        )
        self.assertEqual(h.built, [])

    def test_identity_checks_block_write(self):
        cases = {
            "serial_not_commissioned": dict(
                printer=FakeUxModbus(), CARE_INSPECTOR_PHYSICAL_SERIAL="99999"),
            "printer_identity_mismatch": dict(
                printer=FakeUxModbus(serial=54321),
                CARE_INSPECTOR_PHYSICAL_SERIAL="54321"),
            "model_not_supported": dict(printer=FakeUxModbus(model="UX2-D160W")),
        }
        for detail, options in cases.items():
            with self.subTest(detail):
                h = self.harness(**options)
                self.assertEqual(
                    h.run(physical_command("physical_start")), rejected(detail)
                )
                self.assertEqual(h.printer.writes, [])

    def test_offline_fault_and_warning_block_write(self):
        cases = {
            "printer_offline": FakeUxModbus(connection=0x0030),
            "printer_fault": FakeUxModbus(operation=0x004B),
            "warning_active": FakeUxModbus(warning=0x0031),
        }
        for detail, printer in cases.items():
            with self.subTest(detail):
                h = self.harness(printer)
                self.assertEqual(
                    h.run(physical_command("physical_start")), rejected(detail)
                )
                self.assertEqual(printer.writes, [])

    def test_expiry_rechecked_immediately_before_transmission(self):
        h = self.harness()
        with patch.object(
            worker, "validate_command_target",
            side_effect=PermissionError("Command expired"),
        ):
            outcome = h.run(physical_command("physical_start"))
        self.assertEqual(outcome, rejected("expired_before_transmission"))
        self.assertEqual(h.printer.writes, [])

    def test_lost_write_response_is_uncertain_and_marked(self):
        h = self.harness(FakeUxModbus(write_error=ConnectionError("reset")))
        command = physical_command("physical_start")
        outcome = h.run(command)
        self.assertEqual(outcome, ("uncertain", "physical_uncertain",
                                   "write_response_lost"))
        self.assertEqual(len(h.printer.writes), 1)
        # The durable marker means a crash here would also be uncertain.
        self.assertFalse(mark_physical_transmission(
            h.journal, command["command_id"]))

    def test_modbus_exception_response_is_refused(self):
        h = self.harness(FakeUxModbus(refuse=True))
        outcome = h.run(physical_command("physical_start"))
        self.assertEqual(outcome, ("failed", "physical_refused",
                                   "modbus_exception_response"))

    def test_readback_timeout_is_accepted_unverified(self):
        h = self.harness(FakeUxModbus(after_write=0x0030))
        outcome = h.run(physical_command("physical_start"))
        self.assertEqual(outcome, ("uncertain", "physical_accepted_unverified",
                                   "readback_timeout_0030"))
        self.assertEqual(len(h.printer.writes), 1)
        self.assertGreaterEqual(h.clock.now, 30)

    def test_fault_after_write_is_accepted_unverified(self):
        h = self.harness(FakeUxModbus(after_write=0x004B))
        outcome = h.run(physical_command("physical_start"))
        self.assertEqual(outcome.detail, "fault_after_write")
        self.assertEqual(outcome.state, "uncertain")

    def test_printer_lock_released_while_waiting_for_readback(self):
        # Telemetry must be able to read during verification, otherwise the
        # dashboard reports a false OFFLINE during a slow jet start.
        h = self.harness(FakeUxModbus(transition_reads=4))
        held = {"now": False, "sessions": 0}

        @asynccontextmanager
        async def tracking(environ=None, timeout=0):
            self.assertFalse(held["now"])
            held["now"] = True
            held["sessions"] += 1
            try:
                yield
            finally:
                held["now"] = False

        async def sleep(seconds):
            self.assertFalse(held["now"], "printer lock held during wait")
            await h.clock.sleep(seconds)

        settings = worker.load_physical_settings(h.env)
        command = physical_command("physical_start")
        claim_physical_command(
            settings.journal, command["command_id"], command["command"]
        )
        outcome = asyncio.run(worker.execute_physical_command(
            command, settings, h.env, db_path=settings.journal,
            get_target=lambda url, env: TARGET,
            build_driver=h.build_driver, access=tracking,
            sleep=sleep, monotonic=h.clock.monotonic,
        ))
        self.assertEqual(outcome.result, "physical_verified")
        self.assertGreaterEqual(held["sessions"], 3)
        self.assertEqual(len(h.printer.writes), 1)

    def test_failed_readback_poll_is_retried_without_resending(self):
        printer = FakeUxModbus()
        connects = {"n": 0}
        real_connect = printer.connect

        async def flaky_connect():
            connects["n"] += 1
            if connects["n"] == 2:
                raise ConnectionError("printer busy")
            return await real_connect()

        printer.connect = flaky_connect
        h = self.harness(printer)
        outcome = h.run(physical_command("physical_start"))
        self.assertEqual(outcome.result, "physical_verified")
        self.assertEqual(len(printer.writes), 1)

    def test_unreadable_printer_after_write_is_accepted_unverified(self):
        printer = FakeUxModbus()
        connects = {"n": 0}
        real_connect = printer.connect

        async def dead_after_write():
            connects["n"] += 1
            if connects["n"] > 1:
                raise ConnectionError("gone")
            return await real_connect()

        printer.connect = dead_after_write
        h = self.harness(printer)
        outcome = h.run(physical_command("physical_start"))
        self.assertEqual(outcome, ("uncertain", "physical_accepted_unverified",
                                   "readback_failed"))
        self.assertEqual(len(printer.writes), 1)

    def test_busy_printer_lock_rejects_without_connecting(self):
        h = self.harness()

        @asynccontextmanager
        async def busy(environ=None, timeout=0):
            raise TimeoutError("busy")
            yield

        settings = worker.load_physical_settings(h.env)
        outcome = asyncio.run(worker.execute_physical_command(
            physical_command(), settings, h.env, db_path=settings.journal,
            get_target=lambda url, env: TARGET,
            build_driver=h.build_driver, access=busy,
        ))
        self.assertEqual(outcome, rejected("printer_access_busy"))
        self.assertEqual(h.built, [])


def rejected(detail):
    return ("failed", "physical_rejected", detail)


class PrinterAccessLockTests(unittest.TestCase):

    def test_lock_path_selection(self):
        from collector.printer_access import printer_lock_path
        self.assertEqual(
            printer_lock_path({"CARE_INSPECTOR_PRINTER_LOCK": "/x/p.lock",
                               "CARE_INSPECTOR_MODEM_LOCK": "/y/m.lock"}),
            Path("/x/p.lock"))
        self.assertEqual(
            printer_lock_path({"CARE_INSPECTOR_MODEM_LOCK": "/y/m.lock"}),
            Path("/y/care-inspector-printer.lock"))

    def test_second_holder_times_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"CARE_INSPECTOR_PRINTER_LOCK": str(Path(tmp) / "p.lock")}

            async def scenario():
                async with printer_access(env, timeout=1):
                    with self.assertRaises(TimeoutError):
                        async with printer_access(env, timeout=0.3):
                            pass
                async with printer_access(env, timeout=0.3):
                    return True

            self.assertTrue(asyncio.run(scenario()))

    def test_telemetry_reads_inside_printer_lock(self):
        from collector.pi_telemetry_service import monitor_one_printer

        events = []

        @asynccontextmanager
        async def access():
            events.append("lock")
            yield
            events.append("unlock")

        driver = Mock()
        driver.connect = AsyncMock(side_effect=lambda: events.append("connect") or True)
        driver.read_measurement = AsyncMock(return_value={"device_id": DEVICE_ID})
        driver.disconnect = AsyncMock(side_effect=lambda: events.append("disconnect"))

        def send(url, reading):
            events.append("send")
            return {"status": "stored", "device_id": DEVICE_ID}

        stop = []
        asyncio.run(monitor_one_printer(
            "https://test.invalid", TARGET, DEVICE_ID,
            build_driver=lambda target, printer_id: driver, send=send,
            should_stop=lambda: bool(stop),
            sleep=AsyncMock(side_effect=lambda s: stop.append(1)),
            access=access,
        ))
        self.assertEqual(
            events, ["lock", "connect", "disconnect", "unlock", "send"]
        )


class PhysicalLifecycleTests(unittest.TestCase):
    """Dashboard queue -> signed fetch -> worker -> driver -> signed ack."""

    def setUp(self):
        # Reuse the signed backend fixture without re-running its tests.
        self.api = api_fixture.PiOperationQueueTests("test_physical_queue_disabled")
        self.api.setUp()
        self.addCleanup(self.api.doCleanups)
        self.session = self.api.session
        self.client = self.api.client
        self.key = self.api.key
        self.hardware_id = self.api.hardware_id
        self.physical_test_post = self.api.physical_test_post

        with self.session() as db:
            db.add(Device(
                device_id=DEVICE_ID, source="discovered", online=True,
                status="stopped", temperature_c=0, pressure_mpa=0,
                last_seen=datetime.now(timezone.utc),
                customer_id=42,
            ))
            db.add(PrinterDiscoveryLink(
                device_id=DEVICE_ID,
                collector_id=collector_id_for_pi(self.hardware_id),
                manufacturer="Hitachi", serial_text=str(SERIAL),
                protocol="modbus",
                first_discovered=datetime.now(timezone.utc),
                last_reported=datetime.now(timezone.utc),
            ))
            db.commit()

        self.api.enable_physical_test_delivery()
        self.printer = FakeUxModbus()
        self.h = ExecutionHarness(self, self.printer, commissioned_env())
        self.ack_failures = 0

    @contextmanager
    def transaction(self, env):
        yield self.physical_test_post

    def fetch(self, backend_url, *, post):
        return fetch_physical_commands(
            backend_url, self.hardware_id, self.key, post=post
        )

    def acknowledge(self, backend_url, command_id, result, *, detail="", post):
        if self.ack_failures:
            self.ack_failures -= 1
            raise ConnectionError("SIM7028 TCP connection interrupted")
        return acknowledge_physical_command(
            backend_url, self.hardware_id, self.key, command_id, result,
            detail=detail, post=post,
        )

    def run_worker(self, **overrides):
        options = dict(
            fetch=self.fetch, acknowledge=self.acknowledge,
            transaction=self.transaction, execute=self.h.execute,
        )
        options.update(overrides)
        return worker.run_once(self.h.env, **options)

    def queue_device(self, operation):
        response = self.client.post(
            f"/api/secure/pi-commands/{DEVICE_ID}/physical/{operation}"
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["command_id"]

    def status(self, command_id):
        response = self.client.get(
            f"/api/secure/pi-commands/{DEVICE_ID}/status/{command_id}"
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_dashboard_start_end_to_end(self):
        command_id = self.queue_device("start")
        self.assertEqual(self.status(command_id)["state"], "queued")

        results = self.run_worker()

        self.assertEqual(self.printer.writes, [(REMOTE, 0)])
        self.assertEqual(results[0]["result"], "physical_verified")
        status = self.status(command_id)
        self.assertEqual(status["state"], "completed")
        self.assertEqual(status["result"], "verified")
        self.assertEqual(status["result_detail"], "ready_0031")
        self.assertTrue(status["transmitted"])
        self.assertTrue(status["accepted"])
        self.assertTrue(status["verified"])
        self.assertTrue(status["physical_execution"])
        self.assertEqual(pending_physical_acknowledgements(self.h.journal), [])

    def test_dashboard_stop_end_to_end_then_start_again(self):
        self.printer.operation = 0x0031
        stop_id = self.queue_device("stop")
        self.run_worker()
        self.assertTrue(self.status(stop_id)["physical_execution"])

        start_id = self.queue_device("start")
        self.run_worker()
        self.assertEqual(self.printer.writes, [(REMOTE, 1), (REMOTE, 0)])
        self.assertEqual(self.status(start_id)["result"], "verified")

    def test_already_stopped_reported_without_execution(self):
        command_id = self.queue_device("stop")
        self.run_worker()
        status = self.status(command_id)
        self.assertEqual(status["state"], "completed")
        self.assertEqual(status["result"], "already_in_state")
        self.assertFalse(status["transmitted"])
        self.assertFalse(status["physical_execution"])
        self.assertEqual(self.printer.writes, [])

    def test_uncommissioned_pi_reports_definite_failure(self):
        self.h.env["CARE_INSPECTOR_PHYSICAL_COMMISSIONED"] = "0"
        command_id = self.queue_device("start")
        self.run_worker()
        status = self.status(command_id)
        self.assertEqual(status["state"], "failed")
        self.assertEqual(status["result_detail"], "not_commissioned")
        self.assertFalse(status["transmitted"])
        self.assertEqual(self.h.built, [])
        # A definite failure does not block the next command.
        self.queue_device("start")
        self.assertEqual(len(self.run_worker()), 1)

    def test_redelivered_command_executes_once(self):
        command_id = self.queue_device("start")
        commands = self.fetch("https://test.invalid", post=self.physical_test_post)
        replay = lambda url, *, post: commands + commands
        self.run_worker(fetch=replay)
        self.run_worker(fetch=replay)
        self.assertEqual(self.printer.writes, [(REMOTE, 0)])
        self.assertEqual(get_command_state(self.h.journal, command_id), "completed")

    def test_lost_acknowledgement_recovered_without_reexecution(self):
        command_id = self.queue_device("start")
        self.ack_failures = 1
        with self.assertRaises(ConnectionError):
            self.run_worker()
        self.assertEqual(self.status(command_id)["state"], "delivered")
        self.assertEqual(len(pending_physical_acknowledgements(self.h.journal)), 1)

        self.run_worker()
        self.assertEqual(self.printer.writes, [(REMOTE, 0)])
        self.assertTrue(self.status(command_id)["physical_execution"])

    def test_crash_during_transmission_is_uncertain_and_blocks(self):
        command_id = self.queue_device("start")
        self.fetch("https://test.invalid", post=self.physical_test_post)
        claim_physical_command(self.h.journal, command_id, "physical_start")
        mark_physical_transmission(self.h.journal, command_id)
        # Process killed here; restart:
        self.run_worker()
        status = self.status(command_id)
        self.assertEqual(status["state"], "uncertain")
        self.assertEqual(status["result_detail"],
                         "worker_interrupted_during_transmission")
        self.assertIsNone(status["transmitted"])

        blocked = self.queue_device("stop")
        self.assertEqual(self.run_worker(), [])
        self.assertEqual(self.status(blocked)["state"], "queued")
        self.assertEqual(self.printer.writes, [])

    def test_crash_before_transmission_is_definite_failure(self):
        command_id = self.queue_device("start")
        self.fetch("https://test.invalid", post=self.physical_test_post)
        claim_physical_command(self.h.journal, command_id, "physical_start")
        self.run_worker()
        status = self.status(command_id)
        self.assertEqual(status["state"], "failed")
        self.assertFalse(status["transmitted"])

    def test_unexpected_worker_error_resolved_from_journal(self):
        command_id = self.queue_device("start")

        def broken(command, settings, environ, *, db_path):
            raise AttributeError("bug")

        self.run_worker(execute=broken)
        self.assertEqual(self.status(command_id)["state"], "failed")

    def test_admin_resolves_uncertain_command(self):
        self.printer.write_error = TimeoutError("no response")
        command_id = self.queue_device("start")
        self.run_worker()
        self.assertEqual(self.status(command_id)["state"], "uncertain")

        resolve = f"/api/secure/pi-commands/{DEVICE_ID}/resolve/{command_id}"
        self.assertEqual(self.client.post(resolve).status_code, 403)

        self.api.user = User(email="admin@example.invalid", role="ADMIN",
                         customer_id=None, active=True)
        self.assertEqual(self.client.post(resolve).status_code, 200)
        status = self.status(command_id)
        self.assertEqual(status["state"], "resolved")
        self.assertEqual(status["result"], "uncertain")
        self.assertFalse(status["physical_execution"])

        self.printer.write_error = None
        self.printer.operation = 0x0031
        next_id = self.queue_device("stop")
        self.run_worker()
        self.assertEqual(self.status(next_id)["result"], "verified")

    def test_admin_resolution_limited_to_uncertain_or_stale(self):
        self.api.user = User(email="admin@example.invalid", role="ADMIN",
                         customer_id=None, active=True)
        command_id = self.queue_device("start")
        resolve = f"/api/secure/pi-commands/{DEVICE_ID}/resolve/{command_id}"
        self.assertEqual(self.client.post(resolve).status_code, 409)

        self.fetch("https://test.invalid", post=self.physical_test_post)
        self.assertEqual(self.client.post(resolve).status_code, 409)

        with self.session() as db:
            db.get(PiQueuedCommand, command_id).delivered_at = (
                datetime.now(timezone.utc) - timedelta(minutes=11)
            )
            db.commit()
        self.assertTrue(self.status(command_id)["stale"])
        self.assertEqual(self.client.post(resolve).status_code, 200)

        # The Pi's late result is kept, not applied.
        claim_physical_command(self.h.journal, command_id, "physical_start")
        mark_physical_transmission(self.h.journal, command_id)
        self.run_worker()
        status = self.status(command_id)
        self.assertEqual(status["state"], "resolved")
        self.assertEqual(status["result"], "uncertain")
        self.assertEqual(pending_physical_acknowledgements(self.h.journal), [])

    def test_unsigned_detail_change_rejected(self):
        command_id = self.queue_device("start")
        self.fetch("https://test.invalid", post=self.physical_test_post)

        def tamper(backend_url, route, payload):
            if route.endswith("/physical/ack"):
                payload = dict(payload, detail="ready_0031")
            return self.physical_test_post(backend_url, route, payload)

        with self.assertRaises(AssertionError):
            acknowledge_physical_command(
                "https://test.invalid", self.hardware_id, self.key,
                command_id, "physical_rejected", detail="printer_offline",
                post=tamper,
            )

        response = self.client.post(
            "/api/pi-commands/physical/ack",
            json={"hardware_id": self.hardware_id, "challenge_id": str(uuid4()),
                  "command_id": command_id, "result": "physical_verified",
                  "detail": "Bad Detail", "signature_b64": "A" * 88},
        )
        self.assertEqual(response.status_code, 422)

    def test_delivery_disabled_still_flushes_pending_results(self):
        command_id = self.queue_device("start")
        self.ack_failures = 1
        with self.assertRaises(ConnectionError):
            self.run_worker()

        self.h.env["CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_DELIVERY"] = "0"
        with self.assertRaises(PermissionError):
            self.run_worker()
        self.assertEqual(self.status(command_id)["state"], "completed")


class PhysicalServiceLoopTests(unittest.TestCase):

    def test_transient_errors_back_off_and_continue(self):
        stop = threading.Event()
        calls, waits = [], []

        def run(env):
            calls.append(1)
            if len(calls) < 3:
                raise ConnectionError("modem")
            stop.set()

        worker.run_service({}, run=run, stop=stop, wait=waits.append)
        self.assertEqual(len(calls), 3)
        self.assertGreater(waits[1], waits[0] * 1.2)

    def test_permanent_errors_stop_the_service(self):
        for error in (PermissionError("denied"), ValueError("config"),
                      worker.PhysicalJournalError("disk")):
            with self.subTest(error=type(error).__name__):
                def run(env):
                    raise error
                with self.assertRaises(type(error)):
                    worker.run_service({}, run=run, wait=lambda s: None)

    def test_systemd_unit_contract(self):
        root = Path(__file__).resolve().parents[2] / "collector" / "systemd"
        unit = (root / "care-inspector-physical-commands.service").read_text()
        self.assertIn("-m collector.pi_physical_service", unit)
        self.assertIn("RestartPreventExitStatus=78", unit)
        self.assertIn("/run/lock/care-inspector", unit)
        self.assertIn(
            "ReadWritePaths=/run/lock/care-inspector",
            (root / "care-inspector-pi-telemetry.service").read_text(),
        )

    def test_interval_validated(self):
        with self.assertRaises(ValueError):
            worker.run_service({"CARE_INSPECTOR_PHYSICAL_POLL_SECONDS": "1"},
                               run=lambda env: None)


if __name__ == "__main__":
    unittest.main()
