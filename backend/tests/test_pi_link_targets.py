"""Printer settings set on the dashboard reach the Pi over the link."""

import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app import pi_target_config_api
from backend.app.pi_target_config import PiTargetConfiguration
# Modules, not classes: imported test classes would run again here.
from backend.tests import test_pi_link, test_pi_link_service
from collector.pi_link_client import LinkClient
from collector.pi_link_service import PiLink
from collector.pi_link_targets import TargetSource

PRINTER = {"host": "192.168.1.50", "port": 502,
           "manufacturer": "Hitachi", "protocol": "modbus", "device_id": ""}


def save_targets(session, hardware_id, version, printers):
    with session() as db:
        row = db.get(PiTargetConfiguration, hardware_id)
        if row is None:
            row = PiTargetConfiguration(
                hardware_id=hardware_id, version=version,
                targets_json=json.dumps(printers), updated_by_user_id=1,
                updated_at=datetime.now(timezone.utc),
            )
            db.add(row)
        else:
            row.version = version
            row.targets_json = json.dumps(printers)
        db.commit()


class LinkDeliveryTests(unittest.TestCase):

    def setUp(self):
        fixture = test_pi_link.PiLinkTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture = fixture
        self.session = fixture.session
        PiTargetConfiguration.__table__.create(
            self.session.kw["bind"], checkfirst=True,
        )
        self.sent = []

    def client(self, *, old_backend=False):
        def post(path, payload, timeout):
            self.sent.append(payload)
            status, body = self.fixture.post(path, payload, timeout)
            if old_backend and isinstance(body, dict):
                body.pop("features", None)
            return status, body
        return LinkClient(self.fixture.hardware_id, self.fixture.key, post)

    def test_settings_sent_only_when_the_pi_is_behind(self):
        link = self.client()
        self.assertNotIn("targets", link.exchange(target_version=0))

        save_targets(self.session, self.fixture.hardware_id, 2, [PRINTER])
        reply = link.exchange(target_version=0)
        self.assertEqual(reply["targets"], {"version": 2, "printers": [PRINTER]})

        self.assertNotIn("targets", link.exchange(target_version=2))

    def test_pi_without_dashboard_settings_never_gets_them(self):
        save_targets(self.session, self.fixture.hardware_id, 1, [PRINTER])
        reply = self.client().exchange()
        self.assertNotIn("targets", reply)
        self.assertNotIn("target_version", self.sent[-1])

    def test_older_backend_is_not_sent_the_field(self):
        link = self.client(old_backend=True)
        link.exchange(target_version=0)
        self.assertNotIn("target_version", self.sent[-1])

    def test_dashboard_finds_the_pi_of_a_printer(self):
        save_targets(self.session, self.fixture.hardware_id, 3, [PRINTER])
        app = FastAPI()
        app.include_router(pi_target_config_api.router)
        app.dependency_overrides[pi_target_config_api.get_current_user] = (
            lambda: SimpleNamespace(id=1, role="TECHNICIAN")
        )
        with patch.object(pi_target_config_api, "SessionLocal", self.session):
            with TestClient(app) as client:
                url = "/api/secure/management/pi-targets/by-printer/"
                found = client.get(url + self.fixture.device_id)
                missing = client.get(url + "not-a-printer")

        self.assertEqual(found.status_code, 200, found.text)
        self.assertEqual(found.json()["hardware_id"], self.fixture.hardware_id)
        self.assertEqual(found.json()["version"], 3)
        self.assertEqual(missing.status_code, 404)


class TargetSourceTests(unittest.TestCase):

    def test_cloud_settings(self):
        source = TargetSource("https://x.invalid", {
            "CARE_INSPECTOR_PRINTER_CONFIG_SOURCE": "cloud",
        })
        self.assertEqual(source.version, 0)
        with self.assertRaises(ValueError):
            source.get_target()          # nothing delivered: no guessing
        self.assertFalse(source.take_change())

        source.apply({"version": 1, "printers": [PRINTER]})
        self.assertEqual(source.get_target().host, "192.168.1.50")
        self.assertEqual(source.version, 1)
        self.assertTrue(source.take_change())
        self.assertFalse(source.take_change())   # once

        source.apply({"version": 2, "printers": [dict(PRINTER, port="x")]})
        self.assertEqual(source.version, 2)      # not asked for again
        self.assertEqual(source.get_target().port, 502)   # old one kept
        self.assertFalse(source.take_change())

    def test_local_file_edit_is_noticed(self):
        mtimes = [1]
        source = TargetSource(
            "https://x.invalid",
            {"CARE_INSPECTOR_PRINTER_CONFIG_SOURCE": "local",
             "CARE_INSPECTOR_PRINTER_TARGETS": "/etc/targets.json"},
            get_target=lambda *_: "target",
            stat=lambda _: SimpleNamespace(st_mtime_ns=mtimes[0]),
        )
        self.assertIsNone(source.version)
        self.assertEqual(source.get_target(), "target")
        self.assertFalse(source.take_change())

        mtimes[0] = 2
        self.assertTrue(source.take_change())
        self.assertFalse(source.take_change())

    def test_cloud_uses_the_local_file_until_the_dashboard_has_settings(self):
        mtimes = [1]
        source = TargetSource(
            "https://x.invalid",
            {"CARE_INSPECTOR_PRINTER_CONFIG_SOURCE": "cloud",
             "CARE_INSPECTOR_PRINTER_TARGETS": "/etc/targets.json"},
            get_target=lambda *_: "file target",
            stat=lambda _: SimpleNamespace(st_mtime_ns=mtimes[0]),
        )
        self.assertEqual(source.version, 0)
        self.assertEqual(source.get_target(), "file target")
        self.assertFalse(source.take_change())
        mtimes[0] = 2                      # file edits still apply meanwhile
        self.assertTrue(source.take_change())

        # Unusable first delivery: keep the file, do not ask again.
        source.apply({"version": 1, "printers": [dict(PRINTER, port="x")]})
        self.assertEqual(source.get_target(), "file target")
        self.assertEqual(source.version, 1)
        self.assertFalse(source.take_change())

        source.apply({"version": 2, "printers": [PRINTER]})
        self.assertTrue(source.take_change())
        self.assertEqual(source.get_target().host, "192.168.1.50")

        mtimes[0] = 3                      # the file no longer matters
        self.assertFalse(source.take_change())
        self.assertEqual(source.get_target().host, "192.168.1.50")

    def test_cloud_is_the_default(self):
        source = TargetSource("https://x.invalid", {})
        self.assertTrue(source.cloud)
        self.assertEqual(source.version, 0)

    def test_cloud_mode_ignores_nothing_delivered(self):
        source = TargetSource("https://x.invalid", {
            "CARE_INSPECTOR_PRINTER_CONFIG_SOURCE": "cloud",
        })
        source.apply(None)
        self.assertFalse(source.take_change())


class ResettableReader(test_pi_link_service.FakeReader):

    def __init__(self, reading):
        super().__init__(reading)
        self.resets = 0

    def reset(self):
        self.resets += 1


class LinkSwitchTests(unittest.TestCase):
    """The Pi switches printer settings between commands, never during."""

    def setUp(self):
        service = test_pi_link_service.PiLinkServiceTests()
        self.addCleanup(service.doCleanups)
        service.setUp()
        self.service = service
        backend = service.backend
        PiTargetConfiguration.__table__.create(
            backend.session.kw["bind"], checkfirst=True,
        )
        self.targets = TargetSource("https://x.invalid", {
            "CARE_INSPECTOR_PRINTER_CONFIG_SOURCE": "cloud",
        })
        self.reader = ResettableReader(backend.reading)
        self.link = PiLink(
            service.settings, {}, client=backend.link,
            session=service.session, reader=self.reader,
            worker=service.worker, targets=self.targets,
        )

    def save(self, version, host):
        save_targets(self.service.backend.session,
                     self.service.backend.hardware_id, version,
                     [dict(PRINTER, host=host)])

    def test_new_settings_switch_the_reader(self):
        self.save(1, "192.168.1.50")
        self.link.step()
        self.assertEqual(self.targets.version, 1)
        self.assertEqual(self.targets.get_target().host, "192.168.1.50")
        self.assertEqual(self.reader.resets, 1)

        self.link.step()                 # nothing new
        self.assertEqual(self.reader.resets, 1)

        self.save(2, "192.168.1.60")
        self.link.step()
        self.assertEqual(self.targets.get_target().host, "192.168.1.60")
        self.assertEqual(self.reader.resets, 2)

    def test_switch_waits_for_a_running_command(self):
        service = self.service
        service.release.clear()          # the command keeps running
        service.backend.queue("start")
        self.link.step()                 # command starts
        self.assertTrue(self.link.executing)

        self.save(1, "192.168.1.50")
        self.link.step()                 # settings arrive mid-command
        self.assertEqual(self.targets.version, 1)
        self.assertEqual(self.reader.resets, 0)

        service.release.set()
        self.assertTrue(service.worker.wait(5))
        self.link.step()                 # between commands: switch now
        self.assertEqual(self.reader.resets, 1)


if __name__ == "__main__":
    unittest.main()
