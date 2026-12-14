"""Simulation worker integration tests without printer hardware."""

import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from uuid import uuid4

from collector.pi_simulation_service import run_once
from collector.pi_operation_executor import simulate_operation
from collector.pi_operation_journal import (
    get_command_state,
    pending_acknowledgements,
)


class PiSimulationServiceTests(unittest.TestCase):

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.db = Path(directory.name) / "simulation.db"

        self.env = {
            "CARE_INSPECTOR_BACKEND_URL":
                "https://example.invalid",
            "CARE_INSPECTOR_ENABLE_SIMULATION_COMMANDS": "1",
            "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMANDS": "0",
            "CARE_INSPECTOR_SIMULATION_DEVICE_ID":
                "printer-test-001",
            "CARE_INSPECTOR_SIMULATION_JOURNAL":
                str(self.db),
        }

        self.command = {
            "command_id": str(uuid4()),
            "device_id": "printer-test-001",
            "command": "start",
            "mode": "simulation",
            "physical_execution": False,
            "expires_at": (
                datetime.now(timezone.utc)
                + timedelta(seconds=120)
            ).isoformat(),
        }

        self.fetch = Mock(return_value=[self.command])
        self.ack = Mock(return_value={
            "state": "completed",
            "physical_execution": False,
        })

        self.execute = Mock(wraps=simulate_operation)

    @contextmanager
    def transaction(self, env):
        yield Mock()

    def run_worker(self):
        return run_once(
            environ=self.env,
            fetch=self.fetch,
            acknowledge=self.ack,
            execute=self.execute,
            transaction=self.transaction,
        )

    def test_complete_simulation_workflow(self):
        results = self.run_worker()

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["state"], "completed")
        self.assertFalse(results[0]["physical_execution"])
        self.assertEqual(pending_acknowledgements(self.db), [])
        self.execute.assert_called_once()
        self.ack.assert_called_once()

    def test_acknowledgement_recovers_after_network_failure(self):
        self.ack.side_effect = OSError("Network interrupted")

        with self.assertRaises(OSError):
            self.run_worker()

        command_id = self.command["command_id"]

        self.assertEqual(
            get_command_state(self.db, command_id),
            "completed",
        )

        self.assertEqual(
            pending_acknowledgements(self.db),
            [command_id],
        )

        self.ack.side_effect = None
        self.fetch.return_value = []

        self.run_worker()

        self.assertEqual(pending_acknowledgements(self.db), [])
        self.execute.assert_called_once()
        self.assertEqual(self.ack.call_count, 2)

    def test_completion_atomically_creates_acknowledgement(self):
        simulate_operation(
            self.command,
            "printer-test-001",
            self.db,
            self.env,
        )

        self.assertEqual(
            pending_acknowledgements(self.db),
            [self.command["command_id"]],
        )

    def test_physical_command_rejected(self):
        self.command["physical_execution"] = True

        with self.assertRaises(PermissionError):
            self.run_worker()

        self.execute.assert_not_called()
        self.ack.assert_not_called()

    def test_wrong_printer_rejected(self):
        self.command["device_id"] = "different-printer"

        with self.assertRaises(PermissionError):
            self.run_worker()

        self.ack.assert_not_called()

    def test_physical_enable_flag_rejected(self):
        self.env["CARE_INSPECTOR_ENABLE_PHYSICAL_COMMANDS"] = "1"

        with self.assertRaises(PermissionError):
            self.run_worker()

        self.fetch.assert_not_called()

    def test_simulation_disabled_by_default(self):
        self.env.pop("CARE_INSPECTOR_ENABLE_SIMULATION_COMMANDS")

        with self.assertRaises(PermissionError):
            self.run_worker()

        self.fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
