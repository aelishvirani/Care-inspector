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


class PiOperationQueueTests(PiCommandApiTests):

    def queue_operation(self, operation):
        return self.client.post(
            f"/api/secure/pi-commands/{self.device_id}/simulate/{operation}"
        )

    def test_start_simulation_queue(self):
        response = self.queue_operation("start")

        self.assertEqual(response.status_code, 201)
        result = response.json()

        self.assertEqual(result["command"], "start")
        self.assertEqual(result["mode"], "simulation")
        self.assertEqual(result["state"], "queued")
        self.assertFalse(result["physical_execution"])

    def test_stop_simulation_queue(self):
        response = self.queue_operation("stop")

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["command"], "stop")
        self.assertFalse(response.json()["physical_execution"])

    def test_unsupported_operation_rejected(self):
        response = self.queue_operation("reset")
        self.assertEqual(response.status_code, 400)

    def test_customer_cannot_queue_operation(self):
        self.user.role = "CUSTOMER"
        self.assertEqual(
            self.queue_operation("start").status_code, 403
        )

    def test_other_customer_operation_denied(self):
        self.user.customer_id = 99
        self.assertEqual(
            self.queue_operation("start").status_code, 403
        )

    def test_simulation_not_delivered_to_legacy_pi(self):
        self.queue_operation("start")
        self.queue_operation("stop")

        response = self.fetch()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["commands"], [])

    def test_dry_run_unaffected_by_simulation_queue(self):
        self.queue_operation("start")
        queued = self.queue().json()

        response = self.fetch()

        self.assertEqual(response.status_code, 200)

        commands = response.json()["commands"]

        self.assertEqual(len(commands), 1)
        self.assertEqual(
            commands[0]["command_id"],
            queued["command_id"]
        )
        self.assertEqual(commands[0]["command"], "dry_run")
        self.assertFalse(commands[0]["physical_execution"])

    def fetch_simulation(self, legacy_signature=False):
        from backend.app.pi_command_crypto import (
            simulation_fetch_message
        )

        cid, nonce = self.challenge()

        message_builder = (
            command_fetch_message
            if legacy_signature
            else simulation_fetch_message
        )

        signature = self.key.sign(
            message_builder(
                cid, self.hardware_id, nonce
            )
        )

        return self.client.post(
            "/api/pi-commands/simulation/fetch",
            json={
                "hardware_id": self.hardware_id,
                "challenge_id": cid,
                "signature_b64": base64.b64encode(
                    signature
                ).decode(),
            },
        )

    def test_simulation_fetch(self):
        queued = self.queue_operation("start").json()
        response = self.fetch_simulation()

        self.assertEqual(response.status_code, 200)
        result = response.json()

        self.assertEqual(result["mode"], "simulation")
        self.assertEqual(len(result["commands"]), 1)

        command = result["commands"][0]

        self.assertEqual(
            command["command_id"], queued["command_id"]
        )
        self.assertEqual(command["command"], "start")
        self.assertFalse(command["physical_execution"])

    def test_legacy_signature_cannot_fetch_simulation(self):
        self.queue_operation("start")

        response = self.fetch_simulation(
            legacy_signature=True
        )

        self.assertEqual(response.status_code, 403)

    def test_simulation_duplicate_delivery_blocked(self):
        self.queue_operation("stop")

        first = self.fetch_simulation()
        self.assertEqual(first.status_code, 200)
        self.assertEqual(len(first.json()["commands"]), 1)

        second = self.fetch_simulation()
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["commands"], [])

    def test_simulation_cannot_fetch_dry_run(self):
        self.queue()

        response = self.fetch_simulation()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["commands"], [])


    def ack_simulation(self, command_id):
        from backend.app.pi_command_crypto import (
            simulation_ack_message,
        )

        cid, nonce = self.challenge()

        signature = self.key.sign(
            simulation_ack_message(
                cid, self.hardware_id, nonce,
                command_id, "simulation_completed",
            )
        )

        return self.client.post(
            "/api/pi-commands/simulation/ack",
            json={
                "hardware_id": self.hardware_id,
                "challenge_id": cid,
                "command_id": command_id,
                "result": "simulation_completed",
                "signature_b64": base64.b64encode(
                    signature
                ).decode(),
            },
        )

    def test_signed_simulation_acknowledgement(self):
        queued = self.queue_operation("start").json()
        command_id = queued["command_id"]

        self.assertEqual(
            self.fetch_simulation().status_code, 200
        )

        response = self.ack_simulation(command_id)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["state"], "completed")
        self.assertFalse(response.json()["physical_execution"])

        with self.session() as db:
            command = db.get(PiQueuedCommand, command_id)
            self.assertEqual(command.state, "completed")

    def test_duplicate_simulation_acknowledgement(self):
        command_id = self.queue_operation("stop").json()["command_id"]
        self.fetch_simulation()

        self.assertEqual(
            self.ack_simulation(command_id).status_code, 200
        )
        self.assertEqual(
            self.ack_simulation(command_id).status_code, 200
        )

    def test_undelivered_simulation_cannot_complete(self):
        command_id = self.queue_operation("start").json()["command_id"]

        self.assertEqual(
            self.ack_simulation(command_id).status_code, 409
        )

    def test_simulation_ack_cannot_complete_dry_run(self):
        command_id = self.queue().json()["command_id"]
        self.fetch()

        self.assertEqual(
            self.ack_simulation(command_id).status_code, 404
        )

    def test_dry_run_ack_cannot_complete_simulation(self):
        command_id = self.queue_operation("start").json()["command_id"]
        self.fetch_simulation()

        self.assertEqual(
            self.ack(command_id).status_code, 404
        )

    def test_offline_simulation_delivery(self):
        with self.session() as db:
            db.get(Device, self.device_id).online = False
            db.commit()

        self.assertEqual(self.queue().status_code, 409)

        response = self.queue_operation("start")
        self.assertEqual(response.status_code, 201)

        result = self.fetch_simulation()

        self.assertEqual(result.status_code, 200)
        self.assertEqual(len(result.json()["commands"]), 1)
        self.assertFalse(
            result.json()["commands"][0]["physical_execution"]
        )


    def command_status(self, command_id):
        return self.client.get(
            f"/api/secure/pi-commands/"
            f"{self.device_id}/status/{command_id}"
        )

    def test_command_status_lifecycle(self):
        command_id = self.queue_operation(
            "start"
        ).json()["command_id"]

        response = self.command_status(command_id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["state"], "queued")

        self.fetch_simulation()

        response = self.command_status(command_id)
        self.assertEqual(response.json()["state"], "delivered")
        self.assertIsNotNone(response.json()["delivered_at"])

        self.ack_simulation(command_id)

        response = self.command_status(command_id)
        result = response.json()

        self.assertEqual(result["state"], "completed")
        self.assertEqual(result["mode"], "simulation")
        self.assertFalse(result["physical_execution"])
        self.assertIsNotNone(result["completed_at"])

    def test_command_status_other_customer_denied(self):
        command_id = self.queue_operation(
            "stop"
        ).json()["command_id"]

        self.user.customer_id = 99

        self.assertEqual(
            self.command_status(command_id).status_code,
            403,
        )

    def test_command_status_customer_denied(self):
        command_id = self.queue_operation(
            "start"
        ).json()["command_id"]

        self.user.role = "CUSTOMER"

        self.assertEqual(
            self.command_status(command_id).status_code,
            403,
        )

    def test_unknown_command_status(self):
        self.assertEqual(
            self.command_status(str(uuid4())).status_code,
            404,
        )

    def test_expired_command_status(self):
        command_id = self.queue_operation(
            "start"
        ).json()["command_id"]

        with self.session() as db:
            command = db.get(PiQueuedCommand, command_id)
            command.expires_at = (
                datetime.now(timezone.utc)
                - timedelta(seconds=1)
            )
            db.commit()

        response = self.command_status(command_id)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["state"], "expired")


    def queue_physical(self, operation):
        return self.client.post(
            f"/api/secure/pi-commands/"
            f"{self.device_id}/physical/{operation}"
        )

    def test_physical_queue_disabled(self):
        with patch.dict("os.environ", {
            "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_QUEUE": "0"
        }):
            response = self.queue_physical("start")
            self.assertEqual(response.status_code, 403)

    def test_physical_customer_denied(self):
        self.user.role = "CUSTOMER"

        with patch.dict("os.environ", {
            "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_QUEUE": "1"
        }):
            response = self.queue_physical("start")
            self.assertEqual(response.status_code, 403)

    def test_physical_offline_printer_rejected(self):
        with self.session() as db:
            db.get(Device, self.device_id).online = False
            db.commit()

        with patch.dict("os.environ", {
            "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_QUEUE": "1"
        }):
            response = self.queue_physical("start")
            self.assertEqual(response.status_code, 409)

    def test_physical_queue_isolated(self):
        with patch.dict("os.environ", {
            "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_QUEUE": "1"
        }):
            response = self.queue_physical("start")

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["mode"], "physical")
        self.assertEqual(response.json()["command"], "physical_start")
        self.assertFalse(response.json()["physical_execution"])

        self.assertEqual(self.fetch().json()["commands"], [])
        self.assertEqual(
            self.fetch_simulation().json()["commands"], []
        )

    def test_physical_other_customer_denied(self):
        self.user.customer_id = 99

        with patch.dict("os.environ", {
            "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_QUEUE": "1"
        }):
            response = self.queue_physical("stop")
            self.assertEqual(response.status_code, 403)


    def enable_physical_test_delivery(self):
        env = patch.dict("os.environ", {
            "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_QUEUE": "1",
            "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_DELIVERY": "1",
        })
        env.start()
        self.addCleanup(env.stop)

    def physical_test_post(self, backend_url, route, payload):
        if route == "/api/pi-auth/challenge":
            cid, nonce = self.challenge()
            return {
                "challenge_id": cid,
                "nonce_b64": nonce,
            }

        response = self.client.post(route, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def physical_client_fetch(self):
        from collector.pi_command_client import (
            fetch_physical_commands,
        )

        return fetch_physical_commands(
            "https://test.invalid",
            self.hardware_id,
            self.key,
            post=self.physical_test_post,
        )

    def physical_client_ack(self, command_id, result):
        from collector.pi_command_client import (
            acknowledge_physical_command,
        )

        return acknowledge_physical_command(
            "https://test.invalid",
            self.hardware_id,
            self.key,
            command_id,
            result,
            post=self.physical_test_post,
        )

    def test_physical_delivery_disabled(self):
        with patch.dict("os.environ", {
            "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_DELIVERY": "0"
        }):
            response = self.client.post(
                "/api/pi-commands/physical/fetch",
                json={
                    "hardware_id": self.hardware_id,
                    "challenge_id": str(uuid4()),
                    "signature_b64": "A" * 88,
                },
            )
            self.assertEqual(response.status_code, 503)

    def test_physical_client_delivery(self):
        self.enable_physical_test_delivery()

        queued = self.queue_physical("start")
        self.assertEqual(queued.status_code, 201)

        commands = self.physical_client_fetch()

        self.assertEqual(len(commands), 1)
        self.assertEqual(
            commands[0]["command_id"],
            queued.json()["command_id"],
        )
        self.assertEqual(
            commands[0]["command"], "physical_start"
        )
        self.assertEqual(commands[0]["mode"], "physical")
        self.assertFalse(commands[0]["physical_execution"])

    def test_physical_duplicate_delivery(self):
        self.enable_physical_test_delivery()

        self.queue_physical("start")
        self.assertEqual(len(self.physical_client_fetch()), 1)
        self.assertEqual(self.physical_client_fetch(), [])

    def test_physical_unresolved_command_blocks_next(self):
        self.enable_physical_test_delivery()

        self.queue_physical("start")
        self.assertEqual(len(self.physical_client_fetch()), 1)

        self.queue_physical("stop")
        self.assertEqual(self.physical_client_fetch(), [])

    def test_physical_expired_command(self):
        self.enable_physical_test_delivery()

        command_id = self.queue_physical(
            "start"
        ).json()["command_id"]

        with self.session() as db:
            command = db.get(PiQueuedCommand, command_id)
            command.expires_at = (
                datetime.now(timezone.utc)
                - timedelta(seconds=1)
            )
            db.commit()

        self.assertEqual(self.physical_client_fetch(), [])

    def test_physical_wrong_signature(self):
        self.enable_physical_test_delivery()

        cid, nonce = self.challenge()

        signature = self.key.sign(
            command_fetch_message(
                cid, self.hardware_id, nonce
            )
        )

        response = self.client.post(
            "/api/pi-commands/physical/fetch",
            json={
                "hardware_id": self.hardware_id,
                "challenge_id": cid,
                "signature_b64": base64.b64encode(
                    signature
                ).decode(),
            },
        )

        self.assertEqual(response.status_code, 403)

    def test_physical_acknowledgement_outcomes(self):
        self.enable_physical_test_delivery()

        for state in ("completed", "failed", "uncertain"):
            command_id = self.queue_physical(
                "start"
            ).json()["command_id"]

            self.assertEqual(
                len(self.physical_client_fetch()), 1
            )

            result = "physical_" + state

            response = self.physical_client_ack(
                command_id, result
            )

            self.assertEqual(response["state"], state)

            duplicate = self.physical_client_ack(
                command_id, result
            )

            self.assertEqual(duplicate["state"], state)

            with self.session() as db:
                command = db.get(
                    PiQueuedCommand, command_id
                )
                self.assertEqual(command.state, state)

    def test_physical_fetch_isolated_from_other_modes(self):
        self.enable_physical_test_delivery()

        self.queue()
        self.queue_operation("start")

        self.assertEqual(self.physical_client_fetch(), [])
