"""Kept-open Pi link: signed exchanges, chained nonces, command wait."""

import base64
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.app import (
    pi_cloud_auth_api,
    pi_command_delivery_api,
    pi_commands_api,
    pi_link_api,
)
from backend.app.auth import get_current_user
from backend.app.models import (
    Alert,
    AuditLog,
    Configuration,
    Device,
    Measurement,
    User,
)
from backend.app.pi_cloud_challenges import PiCloudChallenge
from backend.app.pi_command_crypto import physical_ack_message
from backend.app.pi_command_queue import PiQueuedCommand
from backend.app.pi_heartbeat import PiHeartbeat
from backend.tests.test_pi_telemetry import PiTelemetryTests
from collector.pi_link_client import (
    LinkClient,
    confirmed_acknowledgements,
    corrected_reading,
    parse_server_time,
)


class PiLinkTests(unittest.TestCase):

    def setUp(self):
        fixture = PiTelemetryTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()

        self.session = fixture.session
        self.key = fixture.key
        self.hardware_id = fixture.hardware_id
        self.device_id = fixture.device_id
        self.challenge = fixture.challenge

        PiQueuedCommand.__table__.create(fixture.engine)
        PiHeartbeat.__table__.create(fixture.engine)

        for module in (
            pi_cloud_auth_api, pi_commands_api,
            pi_command_delivery_api, pi_link_api,
        ):
            p = patch.object(module, "SessionLocal", self.session)
            p.start()
            self.addCleanup(p.stop)

        env = patch.dict("os.environ", {
            "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_QUEUE": "1",
            "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_DELIVERY": "1",
        })
        env.start()
        self.addCleanup(env.stop)

        self.user = User(
            email="technician@example.invalid", role="TECHNICIAN",
            customer_id=42, active=True,
        )

        with self.session() as db:
            device = db.get(Device, self.device_id)
            device.online = True
            device.status = "stopped"
            db.commit()

        app = FastAPI()
        for module in (
            pi_cloud_auth_api, pi_commands_api,
            pi_command_delivery_api, pi_link_api,
        ):
            app.include_router(module.router)
        app.dependency_overrides[get_current_user] = lambda: self.user

        self.client = TestClient(app)
        self.addCleanup(self.client.close)

        self.paths = []
        self.link = LinkClient(self.hardware_id, self.key, self.post)

    def post(self, path, payload, timeout):
        self.paths.append(path)
        response = self.client.post(path, json=payload)
        return response.status_code, response.json()

    def reading(self, **overrides):
        base = {
            "device_id": self.device_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "stopped",
            "print_count": 7,
            "temperature_c": 24.0,
            "pressure_mpa": 0.0,
            "ink_level_percent": None,
            "makeup_level_percent": None,
        }
        return dict(base, **overrides)

    def queue(self, operation="start"):
        response = self.client.post(
            f"/api/secure/pi-commands/{self.device_id}/physical/{operation}"
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["command_id"]

    def command_state(self, command_id):
        with self.session() as db:
            return db.get(PiQueuedCommand, command_id).state

    # --- authentication -------------------------------------------------

    def test_exchange_stores_reading_and_chains_nonce(self):
        first = self.link.exchange(reading=self.reading())

        self.assertEqual(first["telemetry"], "stored")
        self.assertEqual(first["commands"], [])
        self.assertIsNotNone(self.link.challenge)

        self.link.exchange(reading=self.reading(print_count=8))

        # One challenge for the connection, then only exchanges.
        self.assertEqual(self.paths, [
            "/api/pi-auth/challenge",
            "/api/pi-link/exchange",
            "/api/pi-link/exchange",
        ])

        with self.session() as db:
            self.assertEqual(
                db.scalar(select(func.count()).select_from(Measurement)), 2
            )
            self.assertIsNotNone(db.get(PiHeartbeat, self.hardware_id))
            self.assertTrue(db.get(Device, self.device_id).online)

    def test_used_nonce_is_refused(self):
        self.link.exchange()
        used = dict(self.link.challenge)
        self.link.exchange()

        self.link.challenge = used
        with self.assertRaises(ConnectionError):
            self.link.exchange()

    def test_wrong_key_refused_and_nonce_consumed(self):
        cid, nonce = self.challenge()
        intruder = LinkClient(
            self.hardware_id, Ed25519PrivateKey.generate(), self.post,
        )
        intruder.challenge = {"challenge_id": cid, "nonce_b64": nonce}

        with self.assertRaises(PermissionError):
            intruder.exchange()

        with self.session() as db:
            self.assertEqual(db.get(PiCloudChallenge, cid).state, "rejected")

    def test_reading_changed_after_signing_refused(self):
        cid, nonce = self.challenge()
        self.link.challenge = {"challenge_id": cid, "nonce_b64": nonce}

        original = self.post

        def tamper(path, payload, timeout):
            if path == "/api/pi-link/exchange":
                payload["measurement"]["temperature_c"] = 99.0
            return original(path, payload, timeout)

        self.link.post = tamper

        with self.assertRaises(PermissionError):
            self.link.exchange(reading=self.reading())

        with self.session() as db:
            self.assertEqual(
                db.scalar(select(func.count()).select_from(Measurement)), 0
            )

    def test_late_reading_does_not_break_the_link(self):
        late = self.reading(
            timestamp=(
                datetime.now(timezone.utc) - timedelta(seconds=300)
            ).isoformat()
        )
        reply = self.link.exchange(reading=late)
        self.assertEqual(reply["telemetry"], "stale")
        self.assertIsNotNone(self.link.challenge)

    # --- commands -------------------------------------------------------

    def test_command_delivered_only_when_requested(self):
        command_id = self.queue("start")

        self.assertEqual(self.link.exchange()["commands"], [])
        self.assertEqual(self.command_state(command_id), "queued")

        commands = self.link.exchange(physical=True)["commands"]
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0]["command_id"], command_id)
        self.assertEqual(commands[0]["command"], "physical_start")
        self.assertFalse(commands[0]["physical_execution"])
        self.assertEqual(self.command_state(command_id), "delivered")

    def test_backend_switch_still_blocks_delivery(self):
        command_id = self.queue("start")

        with patch.dict("os.environ", {
            "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_DELIVERY": "0",
        }):
            reply = self.link.exchange(physical=True)

        self.assertEqual(reply["commands"], [])
        self.assertFalse(reply["physical_delivery"])
        self.assertEqual(self.command_state(command_id), "queued")

    def test_waiting_exchange_returns_as_soon_as_command_is_queued(self):
        self.link.exchange()
        queued = {}

        def click_later():
            time.sleep(0.6)
            queued["id"] = self.queue("stop")

        clicker = threading.Thread(target=click_later)
        clicker.start()
        started = time.monotonic()
        reply = self.link.exchange(wait_seconds=10, physical=True)
        elapsed = time.monotonic() - started
        clicker.join()

        self.assertEqual(
            [c["command_id"] for c in reply["commands"]], [queued["id"]]
        )
        self.assertLess(elapsed, 3)

    def test_waiting_exchange_without_command_returns_after_wait(self):
        started = time.monotonic()
        reply = self.link.exchange(wait_seconds=1, physical=True)
        self.assertEqual(reply["commands"], [])
        self.assertGreaterEqual(time.monotonic() - started, 0.9)

    def test_lost_reply_command_is_sent_again(self):
        command_id = self.queue("start")
        self.link.exchange(physical=True)  # reply "lost" on the way back

        self.link.reset()
        again = self.link.exchange(physical=True)["commands"]
        self.assertEqual([c["command_id"] for c in again], [command_id])
        self.assertEqual(self.command_state(command_id), "delivered")

    def test_uncertain_command_blocks_the_next(self):
        first = self.queue("start")
        self.link.exchange(physical=True)
        ack = [(first, "physical_uncertain", "write_response_lost")]
        self.link.exchange(acks=ack, physical=True)
        self.assertEqual(self.command_state(first), "uncertain")

        self.queue("stop")
        self.assertEqual(self.link.exchange(physical=True)["commands"], [])

    # --- results --------------------------------------------------------

    def test_verified_start_result_shows_ready_at_once(self):
        command_id = self.queue("start")
        self.link.exchange(physical=True)

        acks = [(command_id, "physical_verified", "ready_0031")]
        reply = self.link.exchange(acks=acks, physical=True)

        confirmed, refused = confirmed_acknowledgements(acks, reply["acks"])
        self.assertEqual(confirmed, [command_id])
        self.assertEqual(refused, [])
        self.assertEqual(self.command_state(command_id), "completed")

        with self.session() as db:
            self.assertEqual(db.get(Device, self.device_id).status, "ready")

        # Repeated after a lost reply: same answer, nothing changes.
        again = self.link.exchange(acks=acks)
        self.assertEqual(
            confirmed_acknowledgements(acks, again["acks"])[0], [command_id]
        )

    def test_result_is_applied_before_the_older_reading(self):
        command_id = self.queue("stop")
        self.link.exchange(physical=True)

        acks = [(command_id, "physical_already_in_state", "already_stopped")]
        self.link.exchange(
            reading=self.reading(status="ready"), acks=acks,
        )

        with self.session() as db:
            self.assertEqual(db.get(Device, self.device_id).status, "stopped")

    def test_unverified_result_does_not_change_status(self):
        command_id = self.queue("start")
        self.link.exchange(physical=True)

        acks = [(command_id, "physical_accepted_unverified",
                 "readback_timeout_0030")]
        self.link.exchange(acks=acks)

        with self.session() as db:
            self.assertEqual(
                db.get(Device, self.device_id).status, "stopped"
            )

    def test_unknown_result_reported_without_breaking_exchange(self):
        acks = [(str(uuid4()), "physical_verified", "ready_0031")]
        reply = self.link.exchange(reading=self.reading(), acks=acks)

        self.assertEqual(reply["telemetry"], "stored")
        confirmed, refused = confirmed_acknowledgements(acks, reply["acks"])
        self.assertEqual(confirmed, [])
        self.assertEqual(refused, [(acks[0][0], "Command unavailable")])

    def test_classic_acknowledgement_also_shows_status(self):
        command_id = self.queue("stop")
        with self.session() as db:
            device = db.get(Device, self.device_id)
            device.status = "ready"
            db.commit()
        self.link.exchange(physical=True)

        cid, nonce = self.challenge()
        signature = self.key.sign(physical_ack_message(
            cid, self.hardware_id, nonce, command_id,
            "physical_verified", "stopped_0030",
        ))
        response = self.client.post("/api/pi-commands/physical/ack", json={
            "hardware_id": self.hardware_id, "challenge_id": cid,
            "command_id": command_id, "result": "physical_verified",
            "detail": "stopped_0030",
            "signature_b64": base64.b64encode(signature).decode(),
        })
        self.assertEqual(response.status_code, 200, response.text)

        with self.session() as db:
            self.assertEqual(db.get(Device, self.device_id).status, "stopped")


class LinkCryptoMirrorTests(unittest.TestCase):

    def test_backend_and_pi_sign_the_same_bytes(self):
        from backend.app.pi_link_crypto import link_exchange_message as server
        from collector.pi_link_crypto import link_exchange_message as pi

        args = (
            str(uuid4()), "pi-00000000abcdef12",
            base64.b64encode(bytes(32)).decode(),
        )
        kwargs = dict(
            measurement_digest=bytes(range(32)),
            acks=[(str(uuid4()), "physical_verified", "ready_0031"),
                  (str(uuid4()), "physical_rejected", "")],
            wait_seconds=8, physical=True,
        )
        self.assertEqual(server(*args, **kwargs), pi(*args, **kwargs))

    def test_ack_fields_cannot_smuggle_separators(self):
        from collector.pi_link_crypto import link_exchange_message

        with self.assertRaises(ValueError):
            link_exchange_message(
                str(uuid4()), "pi-00000000abcdef12",
                base64.b64encode(bytes(32)).decode(),
                measurement_digest=None,
                acks=[(str(uuid4()), "physical_verified", "a\x01b")],
                wait_seconds=0, physical=False,
            )


class PiClockTests(unittest.TestCase):
    """A Pi whose clock is a day behind (no clock battery, no NTP)."""

    DAY = 24 * 60 * 60

    def setUp(self):
        fixture = PiLinkTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture = fixture
        self.session = fixture.session
        self.client = fixture.client
        self.hardware_id = fixture.hardware_id
        self.reading = fixture.reading
        self.link = LinkClient(
            self.hardware_id, fixture.key, fixture.post,
            wall_clock=lambda: time.time() - self.DAY,
        )

    def behind_reading(self, **overrides):
        stamp = datetime.now(timezone.utc) - timedelta(seconds=self.DAY)
        return self.reading(timestamp=stamp.isoformat(), **overrides)

    def stored_timestamps(self):
        with self.session() as db:
            return [aware(m.timestamp) for m in db.scalars(
                select(Measurement).order_by(Measurement.id)
            )]

    def test_readings_from_a_day_behind_clock_are_stored(self):
        with self.assertLogs("collector.pi_link_client", "WARNING") as logs:
            first = self.link.exchange(reading=self.behind_reading())
            second = self.link.exchange(
                reading=self.behind_reading(print_count=8),
            )

        self.assertEqual(first["telemetry"], "stored")
        self.assertEqual(second["telemetry"], "stored")
        self.assertAlmostEqual(self.link.clock_offset, self.DAY, delta=30)

        # Stored with backend time, not the Pi's.
        now = datetime.now(timezone.utc)
        for stamp in self.stored_timestamps():
            self.assertLess(abs((now - stamp).total_seconds()), 30)

        # Warned once, not on every exchange.
        self.assertEqual(len(logs.output), 1)
        self.assertIn("behind", logs.output[0])

    def test_without_correction_the_backend_still_refuses_old_readings(self):
        # The 120 s check on the backend is unchanged.
        self.link.clock_offset = None
        self.link.challenge = {
            **self.client.post(
                "/api/pi-auth/challenge",
                json={"hardware_id": self.hardware_id},
            ).json(),
        }
        reply = self.link.exchange(reading=self.behind_reading())
        self.assertEqual(reply["telemetry"], "stale")

    def test_replies_carry_server_time(self):
        reply = self.link.exchange(reading=self.behind_reading())
        server = parse_server_time(reply["server_time"])
        now = datetime.now(timezone.utc)
        self.assertLess(abs((now - server).total_seconds()), 5)



class PrinterSignalTests(unittest.TestCase):
    """warning_active / remote_control travel signed and reach the alerts."""

    def setUp(self):
        fixture = PiLinkTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture = fixture
        self.session = fixture.session
        self.reading = fixture.reading
        self.sent = []

        # Creating an alert writes an audit entry.
        AuditLog.__table__.create(self.session.kw["bind"], checkfirst=True)

        with self.session() as db:
            if db.get(Configuration, 1) is None:
                db.add(Configuration(
                    id=1, collector_interval_seconds=5,
                    offline_timeout_seconds=60, temperature_low=18.0,
                    temperature_high=27.5, pressure_low=0.246,
                    pressure_high=0.260, ink_low=70, makeup_low=60,
                    printer_mode="simulator", printer_host="127.0.0.1",
                    printer_port=1502, device_id=1,
                ))
                db.commit()

    def client(self, *, old_backend=False):
        def post(path, payload, timeout):
            self.sent.append(payload)
            status, body = self.fixture.post(path, payload, timeout)
            if old_backend and isinstance(body, dict):
                body.pop("features", None)
            return status, body
        return LinkClient(self.fixture.hardware_id, self.fixture.key, post)

    def active_alerts(self):
        with self.session() as db:
            return {a.alert_type for a in db.scalars(
                select(Alert).where(Alert.active.is_(True))
            )}

    def test_remote_switch_off_reaches_alerts(self):
        link = self.client()
        reply = link.exchange(reading=self.reading(
            status="stopped", remote_control=False, warning_active=True,
        ))
        self.assertEqual(reply["telemetry"], "stored")
        self.assertIn("printer_signals", reply["features"])
        self.assertEqual(self.sent[-1]["measurement"]["remote_control"], False)
        self.assertTrue({"printer_remote_off", "printer_warning"}
                        <= self.active_alerts())

        link.exchange(reading=self.reading(
            status="stopped", remote_control=True, warning_active=False,
        ))
        self.assertFalse({"printer_remote_off", "printer_warning"}
                         & self.active_alerts())

    def test_backend_without_feature_never_receives_signals(self):
        link = self.client(old_backend=True)
        reply = link.exchange(reading=self.reading(remote_control=False))
        self.assertEqual(reply["telemetry"], "stored")
        measurement = self.sent[-1]["measurement"]
        self.assertNotIn("remote_control", measurement)
        self.assertNotIn("warning_active", measurement)

    def test_signal_must_be_a_real_boolean(self):
        link = self.client()
        with self.assertRaises(ValueError):
            link.exchange(reading=self.reading(remote_control="no"))


def aware(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class ClockHelperTests(unittest.TestCase):

    def test_parse_server_time(self):
        self.assertEqual(
            parse_server_time("2026-12-16T09:00:00Z"),
            datetime(2026, 12, 16, 9, tzinfo=timezone.utc),
        )
        for bad in (None, 5, "", "yesterday", "2026-12-16T09:00:00",
                    "2026-12-16T09:00:00Z" + " " * 40):
            self.assertIsNone(parse_server_time(bad), bad)

    def test_corrected_reading(self):
        reading = {"timestamp": "2026-12-15T09:00:00Z", "status": "ready"}
        moved = corrected_reading(reading, 86400.0)
        self.assertEqual(moved["timestamp"], "2026-12-16T09:00:00Z")
        self.assertEqual(moved["status"], "ready")
        self.assertEqual(reading["timestamp"], "2026-12-15T09:00:00Z")

        self.assertIs(corrected_reading(reading, None), reading)
        self.assertIs(corrected_reading(reading, 0.0), reading)
        self.assertIsNone(corrected_reading(None, 5.0))

    def test_a_correct_clock_is_not_reported(self):
        server = datetime.now(timezone.utc).isoformat()
        client = LinkClient("hw", None, None)
        with self.assertNoLogs("collector.pi_link_client", "WARNING"):
            client._learn_clock({"server_time": server})
        self.assertLess(abs(client.clock_offset), 5)

if __name__ == "__main__":
    unittest.main()
