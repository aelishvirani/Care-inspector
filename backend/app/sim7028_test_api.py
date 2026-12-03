"""Isolated SIM7028 receiver for simulated telemetry only."""

import logging
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

router = APIRouter(prefix="/api/test", tags=["sim7028-test"])
logger = logging.getLogger(__name__)


class SIM7028TestPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: Literal["sim7028-test-001"]
    status: Literal["READY", "PRINTING", "STOPPED"]


@router.post("/sim7028")
def receive_test_telemetry(payload: SIM7028TestPayload):
    logger.info(
        "SIM7028 test received: device=%s status=%s",
        payload.device_id,
        payload.status,
    )

    return {
        "received": True,
        "device_id": payload.device_id,
        "status": payload.status,
    }
