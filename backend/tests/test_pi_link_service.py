"""Pi link process: real backend endpoints, real journal, fake printer."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.models import Device
from backend.app.pi_command_queue import PiQueuedCommand
from backend.tests.test_pi_link import PiLinkTests
from collector.pi_link_service import (
    LinkSettings,
    PhysicalWorker,
    PiLink,
    load_link_settings,
)
from collector.pi_operation_journal import pending_physical_acknowledgements
from collector.pi_physical_service import (
    PhysicalJournalError,
    PhysicalOutcome,
    PhysicalSettings,
    process_physical_command,
)


class FakeReader:

    def __init__(self, reading):
        self.reading = reading
        self.calls = 0

    def read(self):
        self.calls += 1
        return self.reading()


class FakeSession:

    def __init__(self):
        self.closed = 0
        self.shut = False

    def close(self):
        self.closed += 1

    def shutdown(self):
        self.shut = True


class PiLinkServiceTests(unittest.TestCase):

    def setUp(self):
        backend = PiLinkTests()
        self.addCleanup(backend.doCleanups)
        backend.setUp()
        self.backend = backend

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.journal = Path(directory.name) / "journal.sqlite3"

        self.physical = PhysicalSettings(
            "https://test.invalid", backend.device_id, self.journal,
        )
        self.settings = LinkSettings(
            "https://test.invalid", 3, True, self.physical,
        )
        self.executed = []
        self.release = threading.Event()
        self.release.set()
        self.outcome = PhysicalOutcome(
            "completed", "physical_verified", "ready_0031",
        )

        async def execute(command, settings, env, *, db_path):
            self.executed.append(command["command_id"])
            self.release.wait(5)
            return self.outcome

        def process(command, settings, env):
            return process_physical_command(
                command, settings, env, execute=execute,
            )

        self.worker = PhysicalWorker(self.physical, {}, process=process)
        self.session = FakeSession()
        self.reader = FakeReader(backend.reading)
        self.waits = []
        original = backend.link.exchange

        def exchange(**kwargs):
            self.waits.append(kwargs["wait_seconds"])
            # Keep tests fast: the server would otherwise hold the request.
            kwargs["wait_seconds"] = 0
            return original(**kwargs)

        backend.link.exchange = exchange
        self.link = PiLink(
            self.settings, {}, client=backend.link, session=self.session,
            reader=self.reader, worker=self.worker,
        )

    def state(self, command_id):
        with self.backend.session() as db:
            return db.get(PiQueuedCommand, command_id).state

    def device_status(self):
        with self.backend.session() as db:
            return db.get(Device, self.backend.device_id).status

    def test_click_to_confirmed_result(self):
        command_id = self.backend.queue("start")

        self.link.step()                 # delivered, worker starts
        self.assertTrue(self.worker.wait(5))
        self.assertEqual(self.executed, [command_id])
        self.assertEqual(
            [c for c, _, _ in
             pending_physical_acknowledgements(self.journal, with_detail=True)],
            [command_id],
        )

        self.link.step()                 # signed result goes out
        self.assertEqual(self.state(command_id), "completed")
        self.assertEqual(self.device_status(), "ready")
        self.assertEqual(
            pending_physical_acknowledgements(self.journal), [],
        )

        self.link.step()
        self.assertEqual(self.executed, [command_id])   # never twice

    def test_exchanges_do_not_wait_while_a_command_runs(self):
        self.release.clear()
        self.backend.queue("stop")

        self.link.step()
        self.assertTrue(self.link.executing)
        self.link.step()
        self.release.set()
        self.worker.wait(5)
        self.link.step()

        self.assertEqual(self.waits, [3, 0, 3])

    def test_command_sent_again_while_running_is_not_started_again(self):
        self.release.clear()
        command_id = self.backend.queue("start")

        self.link.step()
        self.link.step()   # server sends the still-delivered command again
        self.link.step()
        self.release.set()
        self.worker.wait(5)

        self.assertEqual(self.executed, [command_id])

    def test_restart_does_not_repeat_a_finished_command(self):
        command_id = self.backend.queue("start")
        self.link.step()
        self.worker.wait(5)

        # Process restarts before the result was sent.
        fresh_worker = PhysicalWorker(
            self.physical, {}, process=self.worker.process,
        )
        restarted = PiLink(
            self.settings, {}, client=self.backend.link,
            session=self.session, reader=self.reader, worker=fresh_worker,
        )
        self.backend.link.reset()
        restarted.step()
        fresh_worker.wait(5)
        restarted.step()

        self.assertEqual(self.executed, [command_id])
        self.assertEqual(self.state(command_id), "completed")

    def test_journal_fault_in_worker_stops_the_link(self):
        def broken(command, settings, env):
            raise PhysicalJournalError("disk full")

        self.worker.process = broken
        self.backend.queue("start")
        self.link.step()
        self.worker.wait(5)

        with self.assertRaises(PhysicalJournalError):
            self.link.step()

    def test_network_fault_reconnects_with_fresh_nonce(self):
        calls = {"n": 0}
        original = self.backend.link.post

        def flaky(path, payload, timeout):
            calls["n"] += 1
            if calls["n"] == 2:
                raise ConnectionError("modem dropped the connection")
            return original(path, payload, timeout)

        self.backend.link.post = flaky
        stop = threading.Event()
        delays = []

        def wait(seconds):
            delays.append(seconds)
            if len(delays) >= 2:
                stop.set()
            return stop.is_set()

        stop.wait = wait
        self.link.run(stop)

        self.assertEqual(self.session.closed, 1)
        self.assertEqual(delays[0], 1)
        self.assertTrue(self.session.shut)
        self.assertEqual(
            self.backend.paths[-2:],
            ["/api/pi-auth/challenge", "/api/pi-link/exchange"],
        )

    def test_without_physical_delivery_no_command_is_requested(self):
        command_id = self.backend.queue("start")
        settings = self.settings._replace(physical=False,
                                          physical_settings=None)
        link = PiLink(
            settings, {}, client=self.backend.link, session=self.session,
            reader=self.reader,
        )
        link.step()
        self.assertEqual(self.state(command_id), "queued")
        self.assertEqual(self.executed, [])

    def test_printer_unreachable_still_keeps_link_alive(self):
        self.reader.reading = lambda: None
        reply = self.link.step()
        self.assertIsNone(reply["telemetry"])


class LinkSettingsTests(unittest.TestCase):

    def base(self, **extra):
        return dict({
            "CARE_INSPECTOR_BACKEND_URL": "https://care.example.org",
            "CARE_INSPECTOR_TRANSPORT": "sim7028",
        }, **extra)

    def test_defaults(self):
        settings = load_link_settings(self.base())
        self.assertEqual(settings.interval, 8)
        self.assertFalse(settings.physical)
        self.assertIsNone(settings.physical_settings)

    def test_interval_limits(self):
        for value in ("2", "21", "x"):
            with self.assertRaises(ValueError):
                load_link_settings(self.base(
                    CARE_INSPECTOR_LINK_INTERVAL_SECONDS=value,
                ))

    def test_plain_http_refused_over_modem(self):
        with self.assertRaises(ValueError):
            load_link_settings(self.base(
                CARE_INSPECTOR_BACKEND_URL="http://localhost:8000",
            ))

    def test_physical_needs_device_and_journal(self):
        with self.assertRaises(ValueError):
            load_link_settings(self.base(
                CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_DELIVERY="1",
            ))


if __name__ == "__main__":
    unittest.main()
