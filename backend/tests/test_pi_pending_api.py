"""Isolated API tests: untrusted Pi sightings never enroll devices."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app import pi_pending_api
from backend.app.auth import get_current_user
from backend.app.pi_pending_devices import PiPendingDevice
from backend.app.pi_pairing import PiPairingAttempt
from backend.app.pi_registered_devices import PiRegisteredDevice
from collector.pi_pairing_agent import public_key_b64
from collector.pi_pending_announcement import build_pending_announcement


class PendingPiApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        PiPendingDevice.__table__.create(self.engine)
        PiPairingAttempt.__table__.create(self.engine)
        PiRegisteredDevice.__table__.create(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        p = patch.object(pi_pending_api, "SessionLocal", self.sessions)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.engine.dispose)
        self.user = SimpleNamespace(id=1, role="TECHNICIAN")
        app = FastAPI()
        app.include_router(pi_pending_api.router)
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.key = Ed25519PrivateKey.generate()
        self.identity = {
            "hardware_id": "pi-0123456789abcdef",
            "public_key_b64": public_key_b64(self.key),
            "hostname": "care-inspector-pi",
            "model": "Raspberry Pi Model B Plus",
            "mac_address": "b8:27:eb:12:34:56",
        }

    def announcement(self):
        return build_pending_announcement(
            identity_provider=lambda: self.identity, key_provider=lambda: self.key
        )

    def test_valid_sighting_is_untrusted_and_technician_visible(self):
        result = self.client.post("/api/pi-pending/announce", json=self.announcement())
        self.assertEqual(result.status_code, 202, result.text)
        self.assertEqual(result.json(), {"status": "pending_unverified", "registered": False})
        view = self.client.get("/api/secure/management/pi-pending")
        self.assertEqual(view.status_code, 200)
        self.assertEqual(len(view.json()), 1)
        self.assertIsNone(view.json()[0]["customer_id"])
        self.assertFalse(view.json()[0]["trusted_device"])
        with self.sessions() as db:
            self.assertEqual(db.query(PiRegisteredDevice).count(), 0)

    def test_repeat_sighting_does_not_duplicate(self):
        for _ in range(2):
            self.assertEqual(self.client.post("/api/pi-pending/announce", json=self.announcement()).status_code, 202)
        with self.sessions() as db:
            self.assertEqual(db.query(PiPendingDevice).count(), 1)

    def test_customer_cannot_list(self):
        self.client.post("/api/pi-pending/announce", json=self.announcement())
        self.user.role = "CUSTOMER"
        self.assertEqual(self.client.get("/api/secure/management/pi-pending").status_code, 403)

    def test_invalid_signature_is_rejected(self):
        body = self.announcement()
        body["identity"]["hostname"] = "tampered"
        self.assertEqual(self.client.post("/api/pi-pending/announce", json=body).status_code, 400)
        with self.sessions() as db:
            self.assertEqual(db.query(PiPendingDevice).count(), 0)

    def test_same_id_with_different_key_is_rejected(self):
        self.assertEqual(self.client.post("/api/pi-pending/announce", json=self.announcement()).status_code, 202)
        self.key = Ed25519PrivateKey.generate()
        self.identity["public_key_b64"] = public_key_b64(self.key)
        self.assertEqual(self.client.post("/api/pi-pending/announce", json=self.announcement()).status_code, 409)

    def test_unregistered_pis_cannot_use_trusted_device_table(self):
        self.client.post("/api/pi-pending/announce", json=self.announcement())
        with self.sessions() as db:
            self.assertIsNone(db.get(PiRegisteredDevice, self.identity["hardware_id"]))


if __name__ == "__main__":
    unittest.main()
