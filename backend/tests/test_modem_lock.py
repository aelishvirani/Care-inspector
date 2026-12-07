import unittest
import tempfile
from pathlib import Path

from collector.transports.modem_lock import modem_lock


class ModemLockTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "modem.lock"

    def test_lock_acquired(self):
        with modem_lock(self.path):
            self.assertTrue(self.path.exists())

    def test_concurrent_access_blocked(self):
        with modem_lock(self.path):
            with self.assertRaises(TimeoutError):
                with modem_lock(self.path, timeout=0):
                    self.fail("Concurrent access allowed")

    def test_lock_released(self):
        with modem_lock(self.path):
            pass

        with modem_lock(self.path, timeout=0):
            pass

    def test_lock_released_after_exception(self):
        with self.assertRaises(RuntimeError):
            with modem_lock(self.path):
                raise RuntimeError("Simulated failure")

        with modem_lock(self.path, timeout=0):
            pass

    def test_invalid_timeout(self):
        with self.assertRaises(ValueError):
            with modem_lock(self.path, timeout=-1):
                pass


if __name__ == "__main__":
    unittest.main()
