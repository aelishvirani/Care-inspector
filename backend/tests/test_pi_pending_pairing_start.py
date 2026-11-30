"""Technician-only initiation of cloud Pi pairing."""
import unittest
import base64
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from collector.pi_pairing_agent import public_key_b64, signed_message
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app import pi_pending_pairing_api
from backend.app.auth import get_current_user
from backend.app.models import User
from backend.app.pi_pending_devices import PiPendingDevice
from backend.app.pi_physical_confirmation import PiPhysicalConfirmation
from backend.app.pi_pairing import PiPairingAttempt
from backend.app.pi_registered_devices import PiRegisteredDevice


class PendingPairingStartTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        for model in (User, PiPendingDevice, PiPairingAttempt, PiRegisteredDevice, PiPhysicalConfirmation):
            model.__table__.create(self.engine)
        sessions = sessionmaker(bind=self.engine)
        self.sessions = sessions
        patcher = patch.object(pi_pending_pairing_api, "SessionLocal", sessions)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.engine.dispose)
        self.user = SimpleNamespace(id=12, role="TECHNICIAN")
        app = FastAPI()
        app.include_router(pi_pending_pairing_api.router)
        app.include_router(pi_pending_pairing_api.device_router)
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        self.hardware_id = "pi-0123456789abcdef"
        self.key = Ed25519PrivateKey.generate()
        with sessions() as db:
            db.add(PiPendingDevice(
                hardware_id=self.hardware_id, public_key_b64=public_key_b64(self.key),
                hostname="care-inspector-pi", model="Raspberry Pi",
                mac_address="", first_seen=now, last_seen=now,
            ))
            db.commit()

    def start(self):
        return self.client.post(
            f"/api/secure/management/pi-pending/{self.hardware_id}/start"
        )

    def test_start_creates_non_enrolling_short_lived_attempt(self):
        response = self.start()
        self.assertEqual(response.status_code, 201, response.text)
        self.assertFalse(response.json()["registered"])
        self.assertEqual(response.json()["status"], "awaiting_pi_key_proof")
        self.assertNotIn("code", response.json())
        self.assertNotIn("challenge_b64", response.json())
        with self.sessions() as db:
            attempt = db.get(PiPairingAttempt, response.json()["pairing_id"])
            self.assertEqual(attempt.status, "pending_cloud")
            self.assertEqual(attempt.hardware_id, self.hardware_id)
            self.assertEqual(db.query(PiRegisteredDevice).count(), 0)

    def test_pi_can_fetch_only_active_challenge(self):
        started = self.start().json()
        response = self.client.get(
            f"/api/pi-pending/device/{self.hardware_id}/challenge"
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["pairing_id"], started["pairing_id"])
        self.assertEqual(response.json()["status"], "awaiting_pi_key_proof")
        self.assertNotIn("code", response.json())
        self.assertNotIn("public_key_b64", response.json())

    def test_pi_cannot_fetch_challenge_before_start(self):
        response = self.client.get(
            f"/api/pi-pending/device/{self.hardware_id}/challenge"
        )
        self.assertEqual(response.status_code, 404)

    def test_expired_challenge_not_delivered(self):
        from datetime import datetime, timedelta, timezone
        started = self.start().json()
        with self.sessions() as db:
            attempt = db.get(PiPairingAttempt, started["pairing_id"])
            attempt.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()
        response = self.client.get(
            f"/api/pi-pending/device/{self.hardware_id}/challenge"
        )
        self.assertEqual(response.status_code, 404)

    def test_signed_cloud_proof_is_consumed_and_not_enrolled(self):
        started = self.start().json()
        challenge = self.client.get(
            f"/api/pi-pending/device/{self.hardware_id}/challenge"
        ).json()
        signature = base64.b64encode(self.key.sign(signed_message(
            started["pairing_id"], self.hardware_id, challenge["challenge_b64"]
        ))).decode()
        endpoint = f"/api/pi-pending/device/{self.hardware_id}/prove"
        response = self.client.post(endpoint, json={
            "pairing_id": started["pairing_id"], "signature_b64": signature,
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "cloud_key_verified")
        self.assertFalse(response.json()["registered"])
        self.assertTrue(response.json()["physical_confirmation_required"])
        self.assertEqual(self.client.post(endpoint, json={
            "pairing_id": started["pairing_id"], "signature_b64": signature,
        }).status_code, 409)
        with self.sessions() as db:
            self.assertEqual(db.query(PiRegisteredDevice).count(), 0)

    def test_invalid_key_proof_consumes_challenge(self):
        started = self.start().json()
        challenge = self.client.get(
            f"/api/pi-pending/device/{self.hardware_id}/challenge"
        ).json()
        other_key = Ed25519PrivateKey.generate()
        bad_signature = base64.b64encode(other_key.sign(signed_message(
            started["pairing_id"], self.hardware_id, challenge["challenge_b64"]
        ))).decode()
        endpoint = f"/api/pi-pending/device/{self.hardware_id}/prove"
        body = {"pairing_id": started["pairing_id"], "signature_b64": bad_signature}
        self.assertEqual(self.client.post(endpoint, json=body).status_code, 403)
        self.assertEqual(self.client.post(endpoint, json=body).status_code, 409)

    def signed_proof(self):
        started = self.start().json()
        challenge = self.client.get(
            f"/api/pi-pending/device/{self.hardware_id}/challenge"
        ).json()
        signature = base64.b64encode(self.key.sign(signed_message(
            started["pairing_id"], self.hardware_id, challenge["challenge_b64"]
        ))).decode()
        result = self.client.post(
            f"/api/pi-pending/device/{self.hardware_id}/prove",
            json={"pairing_id": started["pairing_id"], "signature_b64": signature},
        )
        self.assertEqual(result.status_code, 200, result.text)
        return started["pairing_id"], result.json()["physical_code"]

    def test_physical_code_confirms_only_with_correct_technician(self):
        pairing_id, code = self.signed_proof()
        with self.sessions() as db:
            entry = db.get(PiPhysicalConfirmation, pairing_id)
            self.assertIsNotNone(entry)
            self.assertNotEqual(entry.code_digest, code)
        url = f"/api/secure/management/pi-pending/{self.hardware_id}/confirm"
        self.user.id = 99
        self.assertEqual(self.client.post(
            url, json={"pairing_id": pairing_id, "code": code},
        ).status_code, 404)
        self.user.id = 12
        response = self.client.post(
            url, json={"pairing_id": pairing_id, "code": code},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["connect_available"])
        self.assertFalse(response.json()["registered"])
        self.assertEqual(self.client.post(
            url, json={"pairing_id": pairing_id, "code": code},
        ).status_code, 409)
        with self.sessions() as db:
            self.assertEqual(db.get(PiPairingAttempt, pairing_id).status, "proof_validated")
            self.assertIsNone(db.get(PiPhysicalConfirmation, pairing_id))
            self.assertEqual(db.query(PiRegisteredDevice).count(), 0)

    def test_wrong_code_five_times_locks_pairing(self):
        pairing_id, code = self.signed_proof()
        url = f"/api/secure/management/pi-pending/{self.hardware_id}/confirm"
        for _ in range(5):
            self.assertEqual(self.client.post(url, json={
                "pairing_id": pairing_id, "code": "AAAAAAAAAA",
            }).status_code, 403)
        self.assertEqual(self.client.post(url, json={
            "pairing_id": pairing_id, "code": code,
        }).status_code, 409)

    def test_expired_code_rejected(self):
        from datetime import datetime, timedelta, timezone
        pairing_id, code = self.signed_proof()
        with self.sessions() as db:
            attempt = db.get(PiPairingAttempt, pairing_id)
            attempt.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()
        response = self.client.post(
            f"/api/secure/management/pi-pending/{self.hardware_id}/confirm",
            json={"pairing_id": pairing_id, "code": code},
        )
        self.assertEqual(response.status_code, 410)

    def test_status_tracks_confirmed_pairing_and_excludes_code(self):
        pairing_id, code = self.signed_proof()
        status_url = f"/api/secure/management/pi-pending/{self.hardware_id}/status"
        before = self.client.get(status_url)
        self.assertEqual(before.status_code, 200)
        self.assertFalse(before.json()["connect_available"])
        self.assertEqual(before.json()["status"], "cloud_key_verified")
        self.assertNotIn("physical_code", before.json())
        self.assertNotIn("challenge_b64", before.json())
        confirmed = self.client.post(
            f"/api/secure/management/pi-pending/{self.hardware_id}/confirm",
            json={"pairing_id": pairing_id, "code": code},
        )
        self.assertEqual(confirmed.status_code, 200)
        after = self.client.get(status_url)
        self.assertEqual(after.status_code, 200)
        self.assertEqual(after.json()["status"], "proof_validated")
        self.assertTrue(after.json()["connect_available"])

    def test_verified_pairing_blocks_second_start(self):
        pairing_id, code = self.signed_proof()
        self.assertEqual(self.start().status_code, 409)
        confirmed = self.client.post(
            f"/api/secure/management/pi-pending/{self.hardware_id}/confirm",
            json={"pairing_id": pairing_id, "code": code},
        )
        self.assertEqual(confirmed.status_code, 200)
        self.assertEqual(self.start().status_code, 409)

    def test_customer_cannot_read_pairing_status(self):
        self.start()
        self.user.role = "CUSTOMER"
        response = self.client.get(
            f"/api/secure/management/pi-pending/{self.hardware_id}/status"
        )
        self.assertEqual(response.status_code, 403)

    def test_customer_cannot_start(self):
        self.user.role = "CUSTOMER"
        self.assertEqual(self.start().status_code, 403)

    def test_repeated_start_rejected(self):
        self.assertEqual(self.start().status_code, 201)
        self.assertEqual(self.start().status_code, 409)

    def test_unknown_hardware_rejected(self):
        self.hardware_id = "pi-00000000deadbeef"
        self.assertEqual(self.start().status_code, 404)


if __name__ == "__main__":
    unittest.main()
