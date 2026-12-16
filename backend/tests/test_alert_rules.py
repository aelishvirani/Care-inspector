"""Alert rules work on printer-neutral fields only (printer_states.py)."""

import unittest
from types import SimpleNamespace

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app import printer_states
from backend.app.alerts import (
    PI_LINK_MIN_OFFLINE_SECONDS,
    effective_offline_timeout,
    evaluate_measurement,
)
from backend.app.database import Base
from backend.app.models import Alert
from collector.printers import states as collector_states


CONFIG = SimpleNamespace(
    temperature_low=18.0, temperature_high=27.5,
    pressure_low=0.246, pressure_high=0.260,
    ink_low=70, makeup_low=60,
)


class AlertRuleTests(unittest.TestCase):

    def setUp(self):
        engine = create_engine(
            "sqlite://", poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        self.db = sessionmaker(bind=engine)()
        self.addCleanup(self.db.close)

    def evaluate(self, **fields):
        data = {
            "device_id": "printer-1", "status": "ready",
            "temperature_c": 20.0, "pressure_mpa": 0.25,
            "ink_level_percent": None, "makeup_level_percent": None,
        }
        data.update(fields)
        evaluate_measurement(self.db, data, CONFIG)
        self.db.commit()

    def active(self):
        return {
            a.alert_type for a in self.db.scalars(
                select(Alert).where(Alert.active.is_(True))
            )
        }

    # --- pressure: only while the jet runs ------------------------------

    def test_low_pressure_alerts_while_ready(self):
        self.evaluate(status="ready", pressure_mpa=0.0)
        self.assertEqual(self.active(), {"pressure_low"})

    def test_no_pressure_alert_outside_jet_running(self):
        for status in ("stopped", "starting", "fault", "unknown_0x0034"):
            self.evaluate(status=status, pressure_mpa=0.0)
            self.assertNotIn("pressure_low", self.active(), status)

    def test_pressure_alert_resolves_when_jet_stops(self):
        self.evaluate(status="ready", pressure_mpa=0.0)
        self.evaluate(status="stopped", pressure_mpa=0.0)
        self.assertEqual(self.active(), set())

    def test_high_pressure_while_printing(self):
        self.evaluate(status="printing", pressure_mpa=0.3)
        self.assertEqual(self.active(), {"pressure_high"})

    # --- printer state ---------------------------------------------------

    def test_fault_gives_one_clear_alert(self):
        # Today's case: fault with 0 MPa -> fault, not PRESSURE LOW.
        self.evaluate(status="fault", pressure_mpa=0.0)
        self.assertEqual(self.active(), {"printer_fault"})

        self.evaluate(status="stopped", pressure_mpa=0.0)
        self.assertEqual(self.active(), set())

    def test_unknown_state_is_never_silent(self):
        self.evaluate(status="unknown_0x0034", pressure_mpa=0.0)
        self.assertEqual(self.active(), {"printer_state_unknown"})
        alert = self.db.scalar(select(Alert))
        self.assertIn("UNKNOWN 0X0034", alert.message)

        self.evaluate(status="ready")
        self.assertEqual(self.active(), set())

    def test_missing_status_counts_as_unknown(self):
        self.evaluate(status=None)
        self.assertIn("printer_state_unknown", self.active())

    def test_warning_flag_and_warning_status(self):
        self.evaluate(status="ready", warning_active=True)
        self.assertEqual(self.active(), {"printer_warning"})
        self.evaluate(status="ready", warning_active=False)
        self.assertEqual(self.active(), set())
        self.evaluate(status="warning")
        self.assertEqual(self.active(), {"printer_warning"})

    def test_remote_switch_off(self):
        self.evaluate(status="stopped", remote_control=False)
        self.assertEqual(self.active(), {"printer_remote_off"})
        self.evaluate(status="stopped", remote_control=True)
        self.assertEqual(self.active(), set())

    def test_printers_without_signals_raise_nothing_extra(self):
        # Simulator / older Pi: no warning_active or remote_control.
        self.evaluate(status="ready")
        self.assertEqual(self.active(), set())

    # --- reservoirs ------------------------------------------------------

    def test_percentage_thresholds(self):
        self.evaluate(ink_level_percent=50, makeup_level_percent=80)
        self.assertEqual(self.active(), {"ink_low"})
        self.evaluate(ink_level_percent=0, makeup_level_percent=80)
        self.assertEqual(self.active(), {"ink_low", "ink_empty"})

    def test_level_printer_alerts_when_empty(self):
        self.evaluate(ink_remaining_label="level_3",
                      makeup_remaining_label="empty")
        self.assertEqual(self.active(), {"makeup_empty"})
        self.evaluate(ink_remaining_label="level_3",
                      makeup_remaining_label="full")
        self.assertEqual(self.active(), set())


class OfflineTimeoutTests(unittest.TestCase):

    def test_pi_link_has_a_floor(self):
        self.assertEqual(
            effective_offline_timeout(15, via_pi_link=True),
            PI_LINK_MIN_OFFLINE_SECONDS,
        )
        self.assertEqual(effective_offline_timeout(120, via_pi_link=True), 120)

    def test_local_collector_uses_configured_value(self):
        self.assertEqual(effective_offline_timeout(15, via_pi_link=False), 15)


class VocabularyMirrorTests(unittest.TestCase):

    def test_backend_and_collector_agree(self):
        for name in ("STATUSES", "JET_RUNNING", "UNKNOWN_PREFIX",
                     "RESERVOIR_EMPTY", "RESERVOIR_FULL"):
            self.assertEqual(
                getattr(printer_states, name),
                getattr(collector_states, name), name,
            )

    def test_unknown_status_format(self):
        status = collector_states.unknown_status(0x34)
        self.assertEqual(status, "unknown_0x0034")
        self.assertFalse(printer_states.is_known_status(status))


if __name__ == "__main__":
    unittest.main()
