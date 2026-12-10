import base64
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app import pi_commands_api, pi_command_delivery_api
from backend.app.auth import get_current_user
from backend.app.models import Device, User
from backend.app.pi_command_queue import PiQueuedCommand
from backend.app.pi_command_crypto import (
    command_fetch_message,
    command_ack_message,
)
from backend.app.pi_cloud_challenges import PiCloudChallenge
from backend.tests.test_pi_telemetry import PiTelemetryTests


class PiCommandApiTests(unittest.TestCase):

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

        for module in (
            pi_commands_api,
            pi_command_delivery_api,
        ):
            p = patch.object(module, "SessionLocal", self.session)
            p.start()
            self.addCleanup(p.stop)

        self.user = User(
            email="technician@example.invalid",
            role="TECHNICIAN",
            customer_id=42,
            active=True,
        )

        with self.session() as db:
            db.get(Device, self.device_id).online = True
            db.commit()

        app = FastAPI()
        app.include_router(pi_commands_api.router)
        app.include_router(pi_command_delivery_api.router)

        app.dependency_overrides[get_current_user] = (
            lambda: self.user
        )

        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def queue(self):
        return self.client.post(
            f"/api/secure/pi-commands/{self.device_id}/dry-run"
        )

    def fetch(self, challenge=None, key=None):
        cid, nonce = challenge or self.challenge()

        signature = (key or self.key).sign(
            command_fetch_message(
                cid, self.hardware_id, nonce
            )
        )

        return self.client.post(
            "/api/pi-commands/fetch",
            json={
                "hardware_id": self.hardware_id,
                "challenge_id": cid,
                "signature_b64": base64.b64encode(
                    signature
                ).decode(),
            },
        )

    def ack(self, command_id):
        cid, nonce = self.challenge()

        signature = self.key.sign(
            command_ack_message(
                cid, self.hardware_id, nonce,
                command_id, "dry_run_completed",
            )
        )

        return self.client.post(
            "/api/pi-commands/ack",
            json={
                "hardware_id": self.hardware_id,
                "challenge_id": cid,
                "command_id": command_id,
                "result": "dry_run_completed",
                "signature_b64": base64.b64encode(
                    signature
                ).decode(),
            },
        )

    def test_technician_can_queue(self):
        response = self.queue()
        self.assertEqual(response.status_code, 201, response.text)
        self.assertFalse(response.json()["physical_execution"])

    def test_customer_cannot_queue(self):
        self.user.role = "CUSTOMER"
        self.assertEqual(self.queue().status_code, 403)

    def test_other_customer_denied(self):
        self.user.customer_id = 99
        self.assertEqual(self.queue().status_code, 403)

    def test_registered_pi_fetches_command(self):
        queued = self.queue().json()
        response = self.fetch()

        self.assertEqual(response.status_code, 200, response.text)

        command = response.json()["commands"][0]

        self.assertEqual(
            command["command_id"], queued["command_id"]
        )
        self.assertFalse(command["physical_execution"])

    def test_wrong_signing_key_rejected(self):
        self.queue()
        response = self.fetch(
            key=Ed25519PrivateKey.generate()
        )
        self.assertEqual(response.status_code, 403)

    def test_challenge_replay_rejected(self):
        challenge = self.challenge()

        self.assertEqual(
            self.fetch(challenge).status_code, 200
        )
        self.assertEqual(
            self.fetch(challenge).status_code, 409
        )

    def test_expired_challenge_rejected(self):
        response = self.fetch(
            challenge=self.challenge(expired=True)
        )
        self.assertEqual(response.status_code, 410)

    def test_expired_command_not_delivered(self):
        command_id = self.queue().json()["command_id"]

        with self.session() as db:
            command = db.get(PiQueuedCommand, command_id)
            command.expires_at = (
                datetime.now(timezone.utc)
                - timedelta(seconds=1)
            )
            db.commit()

        self.assertEqual(self.fetch().json()["commands"], [])

    def test_duplicate_delivery_prevented(self):
        self.queue()

        self.assertEqual(
            len(self.fetch().json()["commands"]), 1
        )
        self.assertEqual(
            self.fetch().json()["commands"], []
        )

    def test_signed_acknowledgement(self):
        command_id = self.queue().json()["command_id"]
        self.fetch()

        response = self.ack(command_id)

        self.assertEqual(response.status_code, 200, response.text)

        with self.session() as db:
            command = db.get(PiQueuedCommand, command_id)
            self.assertEqual(command.state, "completed")

    def test_duplicate_acknowledgement(self):
        command_id = self.queue().json()["command_id"]
        self.fetch()

        self.assertEqual(self.ack(command_id).status_code, 200)
        self.assertEqual(self.ack(command_id).status_code, 200)

    def test_undelivered_command_cannot_complete(self):
        command_id = self.queue().json()["command_id"]
        self.assertEqual(self.ack(command_id).status_code, 409)
