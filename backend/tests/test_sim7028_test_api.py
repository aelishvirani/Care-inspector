import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.sim7028_test_api import router


class SIM7028ReceiverTests(unittest.TestCase):

    def setUp(self):
        app = FastAPI()
        app.include_router(router)
        self.client = TestClient(app)

    def test_valid_payload(self):
        response = self.client.post("/api/test/sim7028", json={
            "device_id": "sim7028-test-001",
            "status": "READY",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "received": True,
            "device_id": "sim7028-test-001",
            "status": "READY",
        })

    def test_invalid_device(self):
        response = self.client.post("/api/test/sim7028", json={
            "device_id": "real-printer-001",
            "status": "READY",
        })
        self.assertEqual(response.status_code, 422)

    def test_invalid_status(self):
        response = self.client.post("/api/test/sim7028", json={
            "device_id": "sim7028-test-001",
            "status": "UNKNOWN",
        })
        self.assertEqual(response.status_code, 422)

    def test_extra_fields_rejected(self):
        response = self.client.post("/api/test/sim7028", json={
            "device_id": "sim7028-test-001",
            "status": "READY",
            "temperature_c": 25.0,
        })
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
