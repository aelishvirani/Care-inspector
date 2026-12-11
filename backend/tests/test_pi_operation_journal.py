import unittest
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from pathlib import Path
from uuid import uuid4

from collector.pi_operation_journal import claim_command


class PiOperationJournalTests(unittest.TestCase):

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db = Path(self.directory.name) / "operations.db"

    def test_new_command(self):
        self.assertTrue(claim_command(self.db, str(uuid4())))

    def test_duplicate_command(self):
        command_id = str(uuid4())
        self.assertTrue(claim_command(self.db, command_id))
        self.assertFalse(claim_command(self.db, command_id))

    def test_different_commands(self):
        self.assertTrue(claim_command(self.db, str(uuid4())))
        self.assertTrue(claim_command(self.db, str(uuid4())))

    def test_invalid_command_id(self):
        with self.assertRaises(ValueError):
            claim_command(self.db, "invalid")

    def test_concurrent_commands(self):
        command_id = str(uuid4())

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(
                lambda _: claim_command(self.db, command_id),
                range(10)
            ))

        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 9)


class PiOperationResultTests(PiOperationJournalTests):

    def test_record_completed(self):
        from collector.pi_operation_journal import record_result

        command_id = str(uuid4())
        self.assertTrue(claim_command(self.db, command_id))
        self.assertTrue(record_result(
            self.db, command_id, "completed"
        ))

    def test_record_failed(self):
        from collector.pi_operation_journal import record_result

        command_id = str(uuid4())
        self.assertTrue(claim_command(self.db, command_id))
        self.assertTrue(record_result(
            self.db, command_id, "failed"
        ))

    def test_uncertain_result_cannot_be_overwritten(self):
        from collector.pi_operation_journal import record_result

        command_id = str(uuid4())
        self.assertTrue(claim_command(self.db, command_id))
        self.assertTrue(record_result(
            self.db, command_id, "uncertain"
        ))
        self.assertFalse(record_result(
            self.db, command_id, "completed"
        ))
        self.assertFalse(claim_command(self.db, command_id))

    def test_unclaimed_result_rejected(self):
        from collector.pi_operation_journal import record_result

        self.assertFalse(record_result(
            self.db, str(uuid4()), "completed"
        ))

    def test_invalid_result_rejected(self):
        from collector.pi_operation_journal import record_result

        with self.assertRaises(ValueError):
            record_result(self.db, str(uuid4()), "invalid")


class PiOperationRecoveryTests(unittest.TestCase):

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db = Path(self.directory.name) / "operations.db"

    def test_unknown_command(self):
        from collector.pi_operation_journal import get_command_state

        self.assertEqual(
            get_command_state(self.db, str(uuid4())),
            "unknown"
        )

    def test_unfinished_command(self):
        from collector.pi_operation_journal import get_command_state

        command_id = str(uuid4())
        self.assertTrue(claim_command(self.db, command_id))
        self.assertEqual(
            get_command_state(self.db, command_id),
            "claimed"
        )
        self.assertFalse(claim_command(self.db, command_id))

    def test_recover_recorded_results(self):
        from collector.pi_operation_journal import (
            get_command_state, record_result
        )

        for state in ("completed", "failed", "uncertain"):
            command_id = str(uuid4())
            self.assertTrue(claim_command(self.db, command_id))
            self.assertTrue(record_result(
                self.db, command_id, state
            ))
            self.assertEqual(
                get_command_state(self.db, command_id),
                state
            )
            self.assertFalse(claim_command(self.db, command_id))
